"""Read-only progress stream. Print only fixed labels and counts, never task data."""
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path.home() / "cirno" / "maintenance"
LABELS = {
    "start": "核对需求和资料", "model": "生成候选修改", "privacy": "隐私预检",
    "repair": "正在自动修正", "plugins": "插件测试", "rust": "Rust 测试与构建",
    "smoke": "模拟 QQ 测试", "ready": "测试通过，等待管理员确认部署",
    "failed": "未能完成，查看 QQ 维护结果", "cancel": "已取消",
    "drawing": "接手绘图任务，接入原生绘图", "live": "正在验证实际绘图和模拟发送",
    "deploy": "部署和健康检查", "online": "已上线", "idle": "等待新任务",
    "retry": "更换修复策略", "check": "复核候选与测试结果",
}


def read(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def line(root):
    state = read(root / "state.json")
    info = read(root / "progress.json")
    phase = info.get("phase")
    if (root / "rollback.json").exists():
        phase = "deploy"
    elif state.get("pending"):
        phase = "ready" if state["pending"]["expires"] > time.time() else "idle"
    elif state.get("status", "").startswith("部署成功") and phase not in ("drawing","live","start"):
        phase = "online"
    elif state.get("status", "").startswith("已取消"):
        phase = "cancel"
    elif state.get("status", "").startswith(("上次任务已中断","部署前检查失败","切换版本时失败","已回滚")):
        phase = "failed"
    elif phase == "ready" and not state.get("paused"):
        phase = "idle"
    elif not info and state.get("paused"):
        return "旧任务已暂停，进度已保留"
    elif not state:
        return "无法读取维护状态"
    label = LABELS.get(phase, "等待状态更新")
    for key, title in (("rounds","轮次"),("lines","已读行数"),("retry","自动调整次数")):
        n = info.get(key)
        if type(n) is int and n > 0:
            label += f"  |  {title} {n}"
    return label


def main():
    last = ""
    heartbeat = 0
    print("Cirno 维护进度  |  北京时间  |  只读，关闭窗口不会中断任务", flush=True)
    while True:
        text = line(ROOT)
        if text != last or time.monotonic() >= heartbeat:
            now = datetime.now(timezone(timedelta(hours=8))).strftime("%H:%M:%S")
            print(f"[{now}]  {text}", flush=True)
            last, heartbeat = text, time.monotonic()+60
        time.sleep(2)


if __name__ == "__main__":
    main()
