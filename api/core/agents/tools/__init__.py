"""The agent's tools. Read tools run at once; action tools pause for human approval."""

from core.agents.tools.actions import CALENDAR_TOOL, EMAIL_TOOL
from core.agents.tools.base import Tool
from core.agents.tools.compare import COMPARE_TOOL
from core.agents.tools.report import REPORT_TOOL
from core.agents.tools.search import SEARCH_TOOL
from core.agents.tools.summarize import SUMMARIZE_TOOL

READ_TOOLS: list[Tool] = [SEARCH_TOOL, SUMMARIZE_TOOL, COMPARE_TOOL, REPORT_TOOL]
ACTION_TOOLS: list[Tool] = [EMAIL_TOOL, CALENDAR_TOOL]
ALL_TOOLS: dict[str, Tool] = {t.name: t for t in READ_TOOLS + ACTION_TOOLS}
