"""Real isolated Compose swap, with a deliberately failing health check."""
import secrets
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
import controller as c


def exercise():
    project="cirno-drill-"+secrets.token_hex(4)
    with tempfile.TemporaryDirectory(dir=c.ROOT) as td:
        root=Path(td)
        doc=f"""name: {project}
services:
  cirno:
    image: local/cirno:0.4-maint
    entrypoint: ["python3","-c","import time; time.sleep(300)"]
    read_only: true
    network_mode: none
    cap_drop: [ALL]
"""
        def image():
            return c.run("compose","images","--quiet","cirno").splitlines()[0].removeprefix("sha256:")

        observations=[]
        def check():
            ver=c.run("compose","ps","-q","cirno")
            current=c.run("inspect","-f","{{.Config.Image}}",ver)
            observations.append(current)
            if len(observations)>1 and current!=c.BASE:
                raise c.Failure("injected health failure")
        panel = root / "panel"
        panel.mkdir()
        (panel / ".env").write_text("DRILL=1\n")
        link = root / "compose.yaml"
        link.symlink_to(panel / "compose.yaml")
        with patch.multiple(c,APP=root,COMPOSE=link.resolve(),
                            STATE=root/"state.json", JOURNAL=root/"rollback.json",RELEASES=root,
                            production=lambda:"test",health=check):
            c.atomic(c.COMPOSE,doc)
            (root/"abc").mkdir()
            candidate="local/cirno:maint-e0e0e0e0"
            pending=dict(id="abc",image=candidate,image_id=c.run("image","inspect","-f","{{.Id}}",candidate),
                         production="test",hash=c.digest({}),rust=True,plugin=False,expires=time.time()+600)
            try:
                c.run("compose","up","-d")
                with patch.object(c,"inspect",lambda name,fmt:c.run("inspect","-f",fmt,c.run("compose","ps","-q","cirno"))):
                    c.deploy(dict(active="initial",seen=[],pending=pending))
                assert candidate in observations and observations[-1]==c.BASE
                assert "已自动回滚" in c.read(c.STATE)["status"] and not c.JOURNAL.exists()
                assert link.is_symlink() and link.read_text()==doc and c.COMPOSE.read_text()==doc
                print("PASS candidate started, injected health failure, restored previous image and canonical config")
            finally:
                c.run("compose","down")


if __name__=="__main__":
    exercise()
