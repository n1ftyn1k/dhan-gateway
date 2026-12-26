"""Links between the documentation pages."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
REPO = "https://github.com/n1ftyn1k/dhan-gateway/blob/main/"
RAW = "https://raw.githubusercontent.com/n1ftyn1k/dhan-gateway/main/"
PYPI_PAGES = [ROOT / "README.md", ROOT / "packages" / "dhan-gateway-mcp" / "README.md"]
PAGES = [*PYPI_PAGES, ROOT / "SECURITY.md", ROOT / "CONTRIBUTING.md", *sorted((ROOT / "docs").glob("*.md"))]


def _prose(page: Path) -> str:
    """The page without code."""
    return re.sub(r"^ *```.*?^ *```|`[^`\n]+`", "", page.read_text(), flags=re.M | re.S)


def _links(page: Path) -> list[str]:
    """Targets of Markdown links and pictures, reference definitions and HTML attributes."""
    found = re.findall(r'\]\(([^)\s]+)[^)]*\)|^\[[^\]]+\]: *(\S+)|(?:src|href)="([^"]+)"', _prose(page), re.M)
    return ["".join(groups) for groups in found]


def _anchors(page: Path) -> set[str]:
    """The anchors GitHub gives the headings of a page."""
    headings = re.findall(r"^#+ (.+)$", re.sub(r"^ *```.*?^ *```", "", page.read_text(), flags=re.M | re.S), re.M)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


@pytest.mark.parametrize("page", PAGES, ids=lambda page: str(page.relative_to(ROOT)))
def test_links_lead_somewhere(page):
    for link in _links(page):
        for prefix in (REPO, RAW):
            if link.startswith(prefix):
                target = ROOT / link.removeprefix(prefix)
                break
        else:
            if re.match(r"\w+:", link):
                continue
            target = page.parent / link if not link.startswith("#") else Path(f"{page}{link}")
        path, _, anchor = str(target).partition("#")
        assert Path(path).exists(), link
        assert not anchor or anchor in _anchors(Path(path)), link


@pytest.mark.parametrize("page", PYPI_PAGES, ids=lambda page: str(page.relative_to(ROOT)))
def test_pypi_can_follow_every_link(page):
    """PyPI shows these pages too and does not resolve relative links."""
    assert [link for link in _links(page) if not re.match(r"https?://|#", link)] == []
