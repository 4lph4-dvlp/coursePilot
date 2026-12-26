"""Read-only access to the Scheduler for commands that must never change Notion."""

from coursepilot.config import Settings
from coursepilot.exceptions import ConfigError
from coursepilot.notion.client import NotionClient
from coursepilot.notion.models import ExistingPage


def read_scheduler_pages(settings: Settings, client: NotionClient | None = None) -> list[ExistingPage]:
    """Returns every Scheduler page in any status.

    Callers get plain page data and never the client, so they have no way to write.
    """
    if not settings.is_notion_configured:
        raise ConfigError(
            "Notion Scheduler 연동이 설정되지 않았습니다. ~/.coursepilot/.env의 NOTION_TOKEN과 "
            "NOTION_DATABASE_ID 또는 NOTION_DATABASE_NAME을 확인하세요."
        )
    client = client or NotionClient(settings=settings)
    target = client.resolve_target()
    client.validate_scheduler_schema(target.data_source_id)
    return client.query_all_pages(target.data_source_id)
