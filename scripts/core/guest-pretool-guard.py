#!/usr/bin/env python3
"""PreToolUse guard hook for madoka guest (read-only) sessions.

Instead of letting agy's headless request-review hard-abort the turn with an
empty response when a guest agent accidentally tries an out-of-policy tool
(e.g. curl, ls, reading files outside media_dir), this hook intercepts
disallowed calls early and returns a clear PreToolUse denial reason as a tool
error result. The agent stays alive in the same turn and can pivot to allowed
read-only tools (search_web, qqscope, reposcope) or answer honestly from what
it already found, while genuine write requests prompt the agent to decline
naturally in character.

Hard security enforcement remains in agy's --settings permissions allow/deny.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
QQSCOPE_BIN = os.environ.get("MADOKA_QQSCOPE_BIN", str(_SCRIPTS_ROOT / "channels" / "qq" / "qqscope"))
REPOSCOPE_BIN = os.environ.get("MADOKA_REPOSCOPE_BIN", str(_SCRIPTS_ROOT / "core" / "reposcope"))
WEBSCOPE_BIN = os.environ.get("MADOKA_WEBSCOPE_BIN", str(_SCRIPTS_ROOT / "core" / "webscope"))
BILISCOPE_BIN = os.environ.get("MADOKA_BILISCOPE_BIN", str(_SCRIPTS_ROOT / "core" / "biliscope"))
HTMLSCOPE_BIN = os.environ.get("MADOKA_HTMLSCOPE_BIN", str(_SCRIPTS_ROOT / "core" / "htmlscope"))
XHSSCOPE_BIN = os.environ.get("MADOKA_XHSSCOPE_BIN", str(_SCRIPTS_ROOT / "core" / "xhsscope"))
LINUXDOSCOPE_BIN = os.environ.get("MADOKA_LINUXDOSCOPE_BIN", str(_SCRIPTS_ROOT / "core" / "linuxdoscope"))

ALLOWED_SKILL_DOC_EXTS = {".md", ".txt"}

SCOPED_HTML_WRITE_TOOLS = {
    "write_file",
    "edit_file",
}

ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

ALWAYS_ALLOWED_TOOLS = {
    "search_web",
    "read_url",
    "read_url_content",
    "fetch_url",
}

READ_FILE_TOOLS = {
    "read_file",
    "view_file",
    "view_file_outline",
    "view_code_item",
}

WRITE_TOOLS = {
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "delete_file",
    "schedule",
    "swarm",
    "run_workflow",
    "invoke_subagent",
    "define_subagent",
    "manage_subagents",
    "send_message",
}

MUTATING_CMD_PATTERNS = (
    r"\b(rm|rmdir|mv|cp|chmod|chown|touch|mkdir|tee|dd|truncate)\b",
    r"\bgit\s+(commit|push|reset|clean|checkout|rebase|merge|branch\s+-[dD])\b",
    r"\bsed\s+-i\b",
    r"\b(launchctl|kill|pkill|killall|reboot|shutdown)\b",
    r"\bqqcli\s+(send-group|send-private|approve-friend|approve-group)\b",
    r"(?:^|\s)>>?(?:\s|$)",
)


def _is_path_within(candidate: str, allowed_dir: str) -> bool:
    if not candidate or not allowed_dir:
        return False
    try:
        cand_real = os.path.realpath(os.path.abspath(candidate))
        dir_real = os.path.realpath(os.path.abspath(allowed_dir))
    except OSError:
        return False
    return cand_real == dir_real or cand_real.startswith(dir_real + os.sep)


def _is_allowed_command(
    cmd: str,
    scope: str,
    media_dir: str,
    repo_ids: List[str],
) -> bool:
    cmd = cmd.strip()
    if not cmd:
        return False

    if scope and media_dir:
        pat = (
            r"^"
            + re.escape(QQSCOPE_BIN)
            + r" --scope "
            + re.escape(scope)
            + r" --media-dir "
            + re.escape(media_dir)
            + r" (history|search|msg|members|essence|files|file-get|forward|download|react|escalate)( [^\r\n;|&`$><\\()]*)?$"
        )
        if re.match(pat, cmd):
            return True

        web_pat = (
            r"^"
            + re.escape(WEBSCOPE_BIN)
            + r" (fetch|head)( [^\r\n;|&`$><\\()]*)?$"
        )
        if re.match(web_pat, cmd):
            return True

        bili_pat = (
            r"^"
            + re.escape(BILISCOPE_BIN)
            + r" --media-dir "
            + re.escape(media_dir)
            + r" (video|frames|audio|search|user|user-videos|hot|rank)( [^\r\n;|&`$><\\()]*)?$"
        )
        if re.match(bili_pat, cmd):
            return True

        html_pat = (
            r"^"
            + re.escape(HTMLSCOPE_BIN)
            + r" --media-dir "
            + re.escape(media_dir)
            + r" render( [^\r\n;|&`$><\\()]*)?$"
        )
        if re.match(html_pat, cmd):
            return True

        xhs_pat = (
            r"^"
            + re.escape(XHSSCOPE_BIN)
            + r" --media-dir "
            + re.escape(media_dir)
            + r" (info|download)( [^\r\n;|&`$><\\()]*)?$"
        )
        if re.match(xhs_pat, cmd):
            return True

        linuxdo_pat = (
            r"^"
            + re.escape(LINUXDOSCOPE_BIN)
            + r" feed (top|latest|develop|resource|gossip|general|welfare)( [^\r\n;|&`$><\\()]*)?$"
        )
        if re.match(linuxdo_pat, cmd):
            return True

    for repo_id in repo_ids:
        rid = repo_id.strip()
        if not rid:
            continue
        pat = (
            r"^"
            + re.escape(REPOSCOPE_BIN)
            + r" --repo "
            + re.escape(rid)
            + r" (find|search|read|tree|log|status)( [^\r\n;|&`$><\\()]*)?$"
        )
        if re.match(pat, cmd):
            return True

    return False


def _looks_mutating_command(cmd: str) -> bool:
    for pat in MUTATING_CMD_PATTERNS:
        if re.search(pat, cmd):
            return True
    return False


def _available_tools_hint(scope: str, media_dir: str, repo_ids: List[str]) -> str:
    parts = ["search_web"]
    if scope and media_dir:
        parts.append("本轮的 qqscope 命令（只读查询含 essence/files/file-get/forward/download，群聊支持 react，遇到合理且未提过的能力/权限诉求可用 escalate 查重并提报管理员审核）")
        parts.append(f"{WEBSCOPE_BIN} fetch <公网URL>（只读网页/公众号抓取）")
        parts.append(f"{BILISCOPE_BIN} --media-dir {media_dir} <video|frames|audio|search|user|user-videos|hot|rank>（B站只读查询、雪碧图抽帧看画面与音频收听）")
        parts.append(f"{XHSSCOPE_BIN} --media-dir {media_dir} <info|download> <小红书链接>（小红书零登录直连读正文与无水印图）")
        parts.append(f"{LINUXDOSCOPE_BIN} feed <top|latest|develop|resource|gossip|general|welfare>（LINUX DO 公开只读 RSS）")
        parts.append(f"{HTMLSCOPE_BIN} --media-dir {media_dir} render --file {media_dir}/work/<名称>.html（断网沙箱将HTML渲染成PNG）")
        parts.append("invoke_subagent(TypeName='image-generator')（原生生图）")
    if repo_ids:
        parts.append("本轮的 reposcope 仓库只读命令（" + "/".join(repo_ids) + "）")
    if media_dir:
        parts.append("read_file 读取本轮媒体目录")
    return "、".join(parts)


def _is_fresh_guest_brain_image(path: str, brain_dir: str, turn_start_raw: str) -> bool:
    if not path or not brain_dir:
        return False
    if not _is_path_within(path, brain_dir):
        return False
    try:
        real_path = Path(os.path.realpath(os.path.abspath(path)))
        real_root = Path(os.path.realpath(os.path.abspath(brain_dir)))
        rel = real_path.relative_to(real_root)
    except Exception:
        return False
    if any(part.startswith(".") for part in rel.parts):
        return False
    if real_path.suffix.lower() not in ALLOWED_IMAGE_EXTS:
        return False
    if not real_path.is_file():
        return False
    try:
        turn_start = float(turn_start_raw)
    except (TypeError, ValueError):
        return False
    try:
        return real_path.stat().st_mtime >= turn_start - 5.0
    except OSError:
        return False


def _is_allowed_guest_skill_doc(path: str, skills_dir: str) -> bool:
    if not path or not skills_dir:
        return False
    if not _is_path_within(path, skills_dir):
        return False
    try:
        real_path = Path(os.path.realpath(os.path.abspath(path)))
        real_root = Path(os.path.realpath(os.path.abspath(skills_dir)))
        rel = real_path.relative_to(real_root)
    except Exception:
        return False
    if not rel.parts or any(part.startswith(".") for part in rel.parts):
        return False
    if real_path.suffix.lower() not in ALLOWED_SKILL_DOC_EXTS:
        return False
    return real_path.is_file()


def _is_allowed_html_work_path(path: str, media_dir: str) -> bool:
    if not path or not media_dir:
        return False
    work_dir = os.path.join(media_dir, "work")
    if not _is_path_within(path, work_dir):
        return False
    ext = os.path.splitext(path)[1].lower()
    return ext in (".html", ".htm")


def evaluate_tool_call(
    payload: Dict[str, Any],
    env: Optional[Dict[str, str]] = None,
) -> Tuple[str, Optional[str]]:
    env_map = env if env is not None else os.environ
    media_dir = (env_map.get("MADOKA_GUEST_MEDIA_DIR") or "").strip()
    scope = (env_map.get("MADOKA_GUEST_SCOPE") or "").strip()
    guest_brain_dir = (env_map.get("MADOKA_GUEST_BRAIN_DIR") or "").strip()
    guest_skills_dir = (env_map.get("MADOKA_GUEST_SKILLS_DIR") or "").strip()
    turn_start_raw = (env_map.get("MADOKA_GUEST_TURN_START") or "").strip()
    repo_ids = [
        r.strip()
        for r in (env_map.get("MADOKA_GUEST_REPOS") or "").split(",")
        if r.strip()
    ]

    tool_call = payload.get("toolCall") or {}
    name = str(tool_call.get("name") or "").strip()
    args = tool_call.get("args") or {}
    if not isinstance(args, dict):
        args = {}

    if name in ALWAYS_ALLOWED_TOOLS:
        return "allow", None

    if name in READ_FILE_TOOLS:
        path = str(
            args.get("Path")
            or args.get("AbsolutePath")
            or args.get("file_path")
            or args.get("path")
            or ""
        ).strip()
        if media_dir and _is_path_within(path, media_dir):
            return "allow", None
        if _is_allowed_guest_skill_doc(path, guest_skills_dir):
            return "allow", None
        if _is_fresh_guest_brain_image(path, guest_brain_dir, turn_start_raw):
            return "allow", None
        hint = _available_tools_hint(scope, media_dir, repo_ids)
        return (
            "deny",
            f"当前为访客只读会话，read_file 仅允许读取本轮媒体目录（{media_dir or '未分配'}）或本轮刚生成的图片，"
            f"不能直接读取宿主其他文件（{path or '未指定路径'}）。"
            f"请不要因为本次拦截就放弃或直接回复「权限不足」，请换其他允许的方式继续完成回答（可用：{hint}），"
            f"或基于已有信息直接诚实回答。",
        )

    if name in SCOPED_HTML_WRITE_TOOLS:
        path = str(
            args.get("Path")
            or args.get("AbsolutePath")
            or args.get("file_path")
            or args.get("path")
            or ""
        ).strip()
        if scope and media_dir and _is_allowed_html_work_path(path, media_dir):
            return "allow", None
        hint = _available_tools_hint(scope, media_dir, repo_ids)
        return (
            "deny",
            f"当前为访客隔离会话，{name} 仅允许在当前轮临时工作目录 {media_dir}/work/ 下编写 .html/.htm 文件供 htmlscope 沙箱渲染，"
            f"禁止写入宿主其他路径（{path or '未指定路径'}）。若确实是在做卡片/海报，请把 HTML 写到 {media_dir}/work/card.html 后调用 htmlscope；"
            f"否则请改用允许的方式（{hint}）或礼貌说明无宿主机写权限。",
        )

    if name == "invoke_subagent":
        type_name = str(args.get("TypeName") or "").strip()
        workspace = str(args.get("Workspace") or "").strip()
        if scope and media_dir and type_name == "image-generator" and workspace in ("", "inherit"):
            return "allow", None
        hint = _available_tools_hint(scope, media_dir, repo_ids)
        return (
            "deny",
            f"当前为访客隔离会话，invoke_subagent 仅允许调用 image-generator 生成图片（禁止调用其他子代理或派生工作区）。"
            f"请按需改用 image-generator 或允许的工具（{hint}）。",
        )

    if name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "").strip()
        if _is_allowed_command(cmd, scope, media_dir, repo_ids):
            return "allow", None
        hint = _available_tools_hint(scope, media_dir, repo_ids)
        if _looks_mutating_command(cmd):
            return (
                "deny",
                "当前为访客只读会话，禁止执行任何修改、写入或越权命令。"
                "如果用户确实是在要求你执行写操作/改文件/改系统，请用自然温和的口吻直接告诉对方当前会话没有写权限、没法代为操作；"
                f"如果只是你想借此辅助查询，请改用允许的只读工具（{hint}）继续完成回答。",
            )
        return (
            "deny",
            f"当前为访客只读会话，不允许执行任意 shell 命令（如 curl/python/cat/ls 等），"
            f"仅允许使用本轮白名单只读命令。请不要直接放弃或回复「权限不足」，"
            f"请换其他思路继续完成回答（例如改用 {hint}，或结合已经检索到的信息直接诚实回答）；"
            f"只有当用户本身确实在要求执行写操作或需要本机权限的操作时，才用自然口吻向对方说明当前没有对应权限。",
        )

    if name in WRITE_TOOLS:
        hint = _available_tools_hint(scope, media_dir, repo_ids)
        return (
            "deny",
            f"当前为访客只读会话，禁止使用写入或控制类工具（{name}）。"
            f"如果用户确实在要求你写文件、改配置或执行写操作，请用自然温和的口吻直接向对方说明当前会话没有写权限、没法代为操作；"
            f"否则请改用允许的只读方式（{hint}）继续回答。",
        )

    hint = _available_tools_hint(scope, media_dir, repo_ids)
    return (
        "deny",
        f"当前为访客只读会话，工具 {name or 'unknown'} 不在允许范围内。"
        f"请不要直接回复「权限不足」放弃回答，请换用允许的只读工具（{hint}）或已有信息继续完成回答；"
        f"除非用户确实要求执行写操作或越权操作，再由你用自然口吻礼貌说明。",
    )


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}

    decision, reason = evaluate_tool_call(payload)
    out: Dict[str, Any] = {"decision": decision}
    if reason:
        out["reason"] = reason
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
