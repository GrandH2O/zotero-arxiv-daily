from datetime import date, datetime, timezone

import requests
from .base import BaseRetriever, register_retriever
from ..protocol import Paper
from ..retrieval_settings import get_lookback_days, get_lookback_start
from loguru import logger
from typing import Any
from time import sleep

@register_retriever("biorxiv")
class BiorxivRetriever(BaseRetriever):
    server = "biorxiv"
    page_size = 30

    def __init__(self, config):
        super().__init__(config)
        if self.retriever_config.category is None:
            raise ValueError(f"category must be specified for {self.name}")

    def _retrieve_raw_papers_by_date(self, start_date: date, end_date: date) -> list[dict[str, Any]]:
        """Retrieve papers posted in ``[start_date, end_date]`` using the date-interval API."""
        retry_num = 10
        delay_time = 10
        collection: list[dict[str, Any]] = []
        cursor = 0
        total: int | None = None
        page_size = self.page_size
        max_pages = 50

        for _ in range(max_pages):
            api_url = (
                f"https://api.biorxiv.org/details/{self.server}/"
                f"{start_date.isoformat()}/{end_date.isoformat()}/{cursor}"
            )
            for i in range(retry_num):
                try:
                    response = requests.get(api_url, timeout=60)
                    response.raise_for_status()
                    break
                except Exception as exc:
                    if i == retry_num - 1:
                        raise exc
                    logger.warning(f"Failed to retrieve papers: {exc}. Retry in {delay_time} seconds.")
                    sleep(delay_time)
            result = response.json()
            messages = result.get("messages") or []
            if not messages:
                logger.warning(f"No API message returned by {api_url}; stopping pagination.")
                break
            if total is None:
                try:
                    total = int(messages[0].get("total", 0) or 0)
                except (TypeError, ValueError):
                    total = 0
            page = result.get("collection") or []
            if not page:
                break
            collection.extend(page)
            cursor += len(page)
            if total and cursor >= total:
                break
            if len(page) < page_size:
                break

        logger.info(
            f"Retrieved {len(collection)} raw {self.name} records for "
            f"{start_date.isoformat()}..{end_date.isoformat()} (total reported: {total})."
        )
        categories = [c.lower() for c in self.retriever_config.category]
        filtered: list[tuple[date, dict[str, Any]]] = []
        for item in collection:
            try:
                item_date = datetime.strptime(item["date"], "%Y-%m-%d").date()
            except (KeyError, TypeError, ValueError):
                continue
            if not (start_date <= item_date <= end_date):
                continue
            if item.get("category") not in categories:
                continue
            filtered.append((item_date, item))
        filtered.sort(key=lambda pair: pair[0], reverse=True)
        collection = [item for _, item in filtered]
        if self.config.executor.debug:
            collection = collection[:10]
        logger.info(
            f"Retrieved {len(collection)} {self.name} papers in the lookback window "
            f"after category and date filtering."
        )
        return collection

    def _retrieve_raw_papers(self) -> list[dict[str, Any]]:
        if get_lookback_days(self.config) is not None:
            now = datetime.now(timezone.utc)
            start = get_lookback_start(self.config, now=now)
            assert start is not None
            return self._retrieve_raw_papers_by_date(start.date(), now.date())

        api_url = f"https://api.biorxiv.org/details/{self.server}/2d"
        retry_num = 10
        delay_time = 10
        for i in range(retry_num):
            try:
                response = requests.get(api_url)
                response.raise_for_status()
                break
            except Exception as e:
                if i == retry_num - 1:
                    raise e
                else:
                    logger.warning(f"Failed to retrieve papers: {str(e)}. Retry in {delay_time} seconds.")
                    sleep(delay_time)
        result = response.json()
        collection = result['collection']
        if len(collection) == 0:
            logger.warning(f"No paper found. API Message: {result['messages']}")
            return []
        dated_collection = [
            (datetime.strptime(c['date'], "%Y-%m-%d").date(), c)
            for c in collection
        ]
        latest_date = max(date for date, _ in dated_collection)
        collection = [c for date, c in dated_collection if date == latest_date]
        categories = [c.lower() for c in self.retriever_config.category]
        collection = [c for c in collection if c['category'] in categories]
        if self.config.executor.debug:
            collection = collection[:10]
        return collection


    def convert_to_paper(self, raw_paper:dict[str, Any]) -> Paper | None:
        title = raw_paper['title']
        authors = [a.strip() for a in raw_paper['authors'].split(';')]
        abstract = raw_paper['abstract']
        pdf_url = f"https://www.{self.server}.org/content/{raw_paper['doi']}v{raw_paper['version']}.full.pdf"
        full_text = None # biorxiv forbids scraping its pdf
        return Paper(
            source=self.name,
            title=title,
            authors=authors,
            abstract=abstract,
            url=pdf_url,
            pdf_url=pdf_url,
            full_text=full_text
        )
