"""A guarded branch of the visitor. Never derive permission from page text."""

import asyncio
import json
import re
import time

from worker import (Result, SHOT_LIMIT, Stop, apply, capture, prop, public_viewport, snapshot)


async def action(root, pattern, optional=False):
    # Do not select by an untrusted CSS selector, script or data attribute.
    candidates = root.locator("button:visible,input[type=submit]:visible,[role=button]:visible")
    matches = []
    for i, label in enumerate(await candidates.evaluate_all(
            """els=>els.map(e=>e.disabled||e.getAttribute('aria-disabled')==='true'?'':(e.innerText||e.value||'').trim())""")):
        if re.fullmatch(pattern, "".join(label.split()), re.I):
            matches.append(candidates.nth(i))
    if not matches and optional:
        return None
    # Sticky navigation and the last page can have identical local buttons.
    # Only open a dialog once. Never resolve multiple submit buttons this way.
    if len(matches) > 1 and all([await x.evaluate(
            "e=>e.type==='button' && !e.form && e.textContent.trim()==='交卷'") for x in matches]):
        return matches[0]
    if len(matches) != 1:
        raise Stop("unsupported")
    return matches[0]


async def paper(tab, wanted):
    page = tab.page
    buttons = page.locator("button:visible,[role=tab]:visible")
    modes = {}
    for i, value in enumerate(await buttons.evaluate_all(
            """els=>els.map(e=>e.disabled?'':(e.innerText||'').trim())""")):
        label = "".join(value.split())
        match = re.fullmatch(r"(?:试卷)?([AB])(?:卷|题)(?:[·：:（(—-].{0,24})?", label, re.I)
        if match:
            name = match.group(1).upper()
        elif re.fullmatch(r"无尽(?:模式|挑战|答题)?|endless(?:mode)?", label, re.I):
            name = "endless"
        else:
            continue
        if name in modes:
            raise Stop("unsupported")
        modes[name] = (buttons.nth(i), value)
    if not modes:
        if wanted != "auto":
            raise Stop("paper")
        return "auto"
    if wanted != "auto" and wanted not in modes:
        raise Stop("paper")
    chosen = await tab.exchange({"modes": list(modes)})
    if chosen not in modes or wanted not in ("auto", chosen):
        raise Stop("invalid")
    if chosen == "endless":
        if not tab.options["count"]:
            raise Stop("count")
        if not tab.options["submit"]:
            raise Stop("submit")
    button, name = modes[chosen]
    if (await button.inner_text()).strip() != name:
        raise Stop("changed")
    if not await button.evaluate("b=>['aria-pressed','aria-selected'].some(a=>b.getAttribute(a)==='true')"):
        await tab.press(button)
    if chosen != "endless" and await button.evaluate(
            "b=>['aria-pressed','aria-selected'].some(a=>b.getAttribute(a)==='false')"):
        raise Stop("changed")
    return chosen


async def fill_nick(root):
    """Only the approved literal nickname. Never fill identity or contact fields."""
    if await root.locator(
            "input[type=password]:visible,input[type=email]:visible,input[type=tel]:visible,"
            "input[type=file]:visible,[contenteditable=true]:visible").count():
        raise Stop("unsafe")
    found = root.locator("input[type=text]:visible,input:not([type]):visible")
    names = await found.evaluate_all(
        """es=>es.map(e=>e.getAttribute('aria-label') || e.labels?.[0]?.innerText || '')""")
    nick = [i for i, name in enumerate(names) if re.fullmatch(
        r"(?:上榜昵称|昵称|排行榜昵称|展示昵称|nickname|displayname)(?:（选填）|\(optional\))?",
        "".join(name.split()), re.I)]
    if len(nick) > 1:
        raise Stop("unsafe")
    if not nick:
        return False
    box = found.nth(nick[0])
    if await box.input_value() not in ("", "Cirno"):
        raise Stop("unsafe")
    await box.fill("Cirno")
    if await box.input_value() != "Cirno":
        raise Stop("changed")
    return True


async def sign(tab, endless=False):
    if not tab.options["submit"]:
        raise Stop("submit")
    page = tab.page
    dialog = page.locator("dialog[open]:visible,[role=dialog]:visible")
    if not await dialog.count():
        main = page.locator("main:visible")
        root = main if await main.count() == 1 else page
        if not endless and await fill_nick(root):
            confirm = await action(root, r"交卷|提交(?:答卷|测验|答案|结果)?|完成测试|submit(?:quiz|answers)?|finish")
            return await tab.submit(confirm)
        button = await action(root, r"结束本次(?:答题)?" if endless else
                              r"交卷|提交(?:答卷|测验|答案|结果)?|完成测试|submit(?:quiz|answers)?|finish")
        # A local dialog may open. A submit with no verifiable nickname is blocked.
        if await button.evaluate("e=>!!e.form && e.type==='submit'"):
            raise Stop("submit")
        await tab.press(button)
    if await dialog.count() != 1 or not await fill_nick(dialog):
        raise Stop("submit")
    warnings = dialog.locator(".quiz-warning:visible,[role=alert]:visible")
    if await warnings.count() or await dialog.locator("textarea:visible,select:visible,input:visible").count() != 1:
        raise Stop("changed")
    confirm = await action(dialog, r"结束并上榜|确认结束" if endless else
                           r"确认交卷|提交答卷|提交|确认提交|submit(?:quiz)?|confirm(?:submission)?")
    await tab.submit(confirm)


async def local_result(tab, state, refs, view):
    if not tab.options["shot"]:
        await refs.dispose()
        if view["sensitive"] or not view["result"]:
            raise Stop("unsafe")
        return Result(view["result"], b"")
    return await capture(tab.page, state, refs, view)


async def score(tab, previous, endless=False):
    page = tab.page
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        tab.check()
        heading = page.locator(".quiz-stamp.graded:visible")
        if endless:
            heading = page.locator(".endless-stats:visible")
        if await heading.count() == 1 and (not endless or await page.get_by_role("heading",name="本次成绩").count()):
            await heading.scroll_into_view_if_needed()
            await asyncio.sleep(.35)
            raw = (await heading.inner_text()).strip()
            if endless:
                nums = await heading.locator("dd").all_text_contents()
                if (len(nums) != 4 or not all(v.isdecimal() for v in nums) or
                        int(nums[0]) != tab.options["count"] or int(nums[1]) > int(nums[0])):
                    raise Stop("unconfirmed")
                title = "答对 " + nums[1] + " 题，共 " + nums[0] + " 题"
            else:
                title = "".join(raw.split())
                if not re.fullmatch(r"\d{1,4}(?:\.\d{1,2})?分", title):
                    raise Stop("unconfirmed")
            if not tab.options["shot"]:
                if await page.locator("[data-private]:visible").count():
                    raise Stop("unsafe")
                return Result(title, b"")
            png = await score_view(tab)
            if (not png or len(png) > SHOT_LIMIT or raw != (await heading.inner_text()).strip()
                    or await page.locator("dialog[open],input[type=password]:visible").count()):
                raise Stop("screenshot")
            return Result(title, png)
        refs, view = await snapshot(page, None, {"denied":False}, .18)
        if view["result"] and view["result"] != previous:
            return await local_result(tab, {"denied":False}, refs, view)
        await refs.dispose()
        await asyncio.sleep(.15)
    raise Stop("unconfirmed")


async def score_view(tab):
    # Mask unrelated page chrome (including footer contact details and the row
    # of numbered navigation buttons). Leave the actual paper and grade intact.
    page = tab.page
    if await page.locator("main .quiz-stamp.graded,main .endless-stats").count() != 1:
        raise Stop("screenshot")
    style = await page.add_style_tag(content="""
        body :not(main):not(main *):not(:has(main)), aside, aside *,
        footer, footer *, nav, nav *, main button, .quiz-exposure, .quiz-exposure * {
            visibility: hidden !important
        }
    """)
    try:
        await tab.check_screen()
        png = await public_viewport(page)
        await tab.check_screen()
        return png
    finally:
        await style.evaluate("e=>e.remove()")


async def play_endless(tab):
    page = tab.page
    modal = page.locator("dialog[open]:visible,[role=dialog]:visible")
    if await modal.count() != 1:
        raise Stop("unsupported")
    if await modal.locator("input[type=password],input[type=text],input[type=file],textarea").count():
        raise Stop("unsafe")
    await tab.submit(await action(modal, r"开始答题|开始挑战|start"))
    state = {"denied":False}
    for turn in range(tab.options["count"]):
        refs, view = await snapshot(page, None, state, 3)
        if len(view["questions"]) != 1:
            raise Stop("unsupported")
        await solve(tab, refs, view, state)
        await tab.submit(await action(page, r"提交答案|确认答案|submitanswer"))
        if turn + 1 == tab.options["count"]:
            await sign(tab, True)
            return await score(tab, "", True)
        await tab.press(await action(page, r"下一题|下一轮|next(?:question)?"))
    raise Stop("count")


async def solve(tab, refs, view, state):
    qs = view["questions"]
    if await tab.page.locator("[data-private]:visible, input[type=password]:visible, input[type=tel]:visible").count():
        raise Stop("unsafe")
    submitted = await tab.exchange({"questions": qs})
    tab.check()
    await refs.dispose()
    fresh, check = await snapshot(tab.page, None, state, .6)
    if check["questions"] != qs:
        raise Stop("changed")
    await apply(fresh, qs, submitted)
    await fresh.dispose()
    tab.check()
    await tab.exchange({"applied":True})
    await asyncio.sleep(.26)


async def exam(tab, opts):
    tab.options = opts
    page = tab.page
    if await page.locator("input[type=password]:visible,input[type=file]:visible").count():
        raise Stop("unsafe")
    if re.search(r"正式考试|期末考试|代考|报名表|入学考试|注册账号|投票活动|final exam|proctored",
                 (await page.title()) + " " + (await page.locator("h1").first.inner_text() if await page.locator("h1").count() else ""), re.I):
        raise Stop("unsafe")
    mode = await paper(tab, opts["paper"])
    if mode == "endless":
        return await play_endless(tab)
    state = {"denied":False}
    started = False
    seen = set()
    previous = None
    while True:
        refs, view = await snapshot(page, previous, state, 3)
        qs = view["questions"]
        if not qs:
            if not started and not seen and view["start"]:
                started = True
                await tab.press((await prop(refs, "begin")).as_element())
                await refs.dispose()
                continue
            if seen and view["finish"]:
                await sign(tab)
                return await score(tab, view["result"])
            raise Stop(tab.loss or "unsupported")
        mark = json.dumps(qs, sort_keys=True, ensure_ascii=False)
        if mark in seen:
            raise Stop("repeat")
        seen.add(mark)
        await solve(tab, refs, view, state)
        previous = qs
        prior = view["result"]
        refs, after = await snapshot(page, None, state, 1.6)
        if after["result"] and after["result"] != prior and (not after["questions"] or after["questions"] == qs):
            return await local_result(tab, state, refs, after)
        if after["questions"] and after["questions"] != qs:
            await refs.dispose()
            continue
        if after["next"] and after["canNext"]:
            await tab.press((await prop(refs, "nav")).as_element())
            await refs.dispose()
            continue
        if after["reveal"] and after["canReveal"]:
            await tab.press((await prop(refs, "show")).as_element())
            await refs.dispose()
            return await score(tab, prior)
        if after["finish"]:
            await refs.dispose()
            await sign(tab)
            return await score(tab, prior)
        raise Stop(tab.loss or "unconfirmed")
