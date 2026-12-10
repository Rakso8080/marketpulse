"""Local browser-agent missions.

The spider is deliberately split from the analysis engine:

* discovery and crawling only collect pages and structured facts;
* verification cross-checks those facts;
* the optional local model writes interpretation, never facts.

Nothing here places trades or bypasses access controls.
"""

from marketpulse.spider.policies import PolicyError, UrlPolicy
from marketpulse.spider.extract import ExtractedPage, extract_html

__all__ = ["PolicyError", "UrlPolicy", "ExtractedPage", "extract_html"]
