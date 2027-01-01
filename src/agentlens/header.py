"""The title bar of every screen: Textual's, but it may be closed before it's drawn."""

from __future__ import annotations

from textual.css.query import NoMatches
from textual.dom import NoScreen
from textual.widgets import Header as TextualHeader
from textual.widgets._header import HeaderTitle


class Header(TextualHeader):
    """Textual's writes its title a moment after it opens. On a screen closed within that moment the title is gone
    by then, and the error took the whole app down. Saying the screen is gone instead, it lets it be."""

    def query_one(self, selector, expect_type=None):
        try:
            return super().query_one(selector, expect_type)
        except NoMatches as e:
            if selector is HeaderTitle:
                raise NoScreen("the title bar closed before its title was written") from e
            raise
