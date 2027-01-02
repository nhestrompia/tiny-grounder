"""open_page: go to a web address, or back to the previous page (a list after a detail page)."""
from __future__ import annotations

from typing import Any

from ..base import WEB, Attempt, Skill, SkillContext, arg
from ..common import data_of, window_title


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    where = str(a["url"]).strip()
    ctx.memo["before"] = ctx.state.url if ctx.state is not None else ""
    if where.casefold() in ("back", "previous", "previous page"):
        await ctx.run("act", {"actions": [{"op": "back"}], "platform": "web"})
        return
    if not where.startswith(("http://", "https://", "/")):
        ctx.fail("bad_url", "give a full web address (http://...) or 'back'", final=True)
    if where.startswith("/") and ctx.state is not None and ctx.state.url:
        scheme, _, rest = ctx.state.url.partition("://")
        where = f"{scheme}://{rest.split('/', 1)[0]}{where}"
    await ctx.run("open", {"destination": where, "platform": "web"})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    data = data_of(ctx.last)
    surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    url = str(data.get("url") or surf.get("url") or "")
    if url and url != ctx.memo.get("before"):
        return True, f"now at {url} ({window_title(ctx.last)})"
    return False, "the page did not change"


SKILL = Skill("open_page", "Go to a web address the goal or a page gives, or 'back' to the previous page (e.g. the "
              "list after a detail page).", {"url": arg("a full web address, a /path on this site, or 'back'")},
              ("url",), (Attempt("open", run),), check, platforms=(WEB,))
