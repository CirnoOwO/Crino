"""Synthetic release histories. No Docker daemon, deployment files or network required."""
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c


def image(n):
    return [f"local/cirno:maint-{n:012x}", f"sha256:{n:064x}"]


class Retention(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.enterContext(patch.multiple(c, STATE=root/"state.json", JOURNAL=root/"rollback.json",
                                         COMPOSE=root/"compose.yaml", RELEASES=root))
        self.enterContext(patch.object(c, "run", side_effect=self.docker))
        self.current = image(4)
        self.inventory = dict(image(n) for n in range(1, 7))
        self.used = [self.current[1]]
        self.extra = []
        self.deleted = []
        self.error = None
        self.path = root/"image-history.json"
        self.pending = dict(id="new", image=self.current[0], image_id=self.current[1],
                            rust=True, plugin=False, production="ok", expires=time.time()+60, hash=c.digest({}))
        self.start = dict(stable=[image(3), image(2), image(1)], retired=[])
        c.save(self.path, self.start)
        c.COMPOSE.write_text("fixture")
        c.save(c.STATE, {"active": "new"})

    def docker(self, *args, **kwargs):
        if args[0] == "inspect":
            if args[1] == "--type":
                return "\n".join(self.used)
            return " ".join(self.current)
        if args[:2] == ("image", "ls"):
            return "\n".join(" ".join(p) for p in self.inventory.items())
        if args[:3] == ("compose", "config", "--images"):
            return "\n".join([self.current[0]] + self.extra)
        if args[0] == "ps":
            self.assertIn("-aq", args)
            return "live\nstopped"
        if args[:2] == ("image", "inspect"):
            if args[-1].startswith("sha256:"):
                return json.dumps([k for k, v in self.inventory.items() if v == args[-1]])
            return self.inventory[args[-1]]
        if args[:2] == ("image", "rm"):
            self.assertEqual(args, ("image", "rm", "--no-prune", args[-1]))
            self.assertFalse(c.JOURNAL.exists())
            self.assertNotIn(args[-1], [v for _, v in c.read(self.path)["stable"]])
            if self.error:
                raise self.error
            self.deleted.append(args[-1])
            return ""
        self.fail(str(args))

    def commit(self):
        c.retain_images(self.pending, image(3))
        return c.read(self.path)

    def test_rotation_and_repeated_plugin_update(self):
        self.assertEqual(self.commit(), dict(stable=[image(4), image(3), image(2)], retired=[]))
        self.pending.update(rust=False, plugin=True)
        self.commit()
        self.assertEqual(self.deleted, [image(1)[1]])
        self.current = image(5)
        self.pending.update(image=self.current[0], image_id=self.current[1], rust=True)
        c.retain_images(self.pending, image(4))
        self.assertEqual(self.deleted, [image(1)[1], image(2)[1]])
        self.assertEqual(c.read(self.path)["stable"], [image(5), image(4), image(3)])

    def test_retry_after_timeout(self):
        self.error = subprocess.TimeoutExpired("docker", 6)
        self.assertEqual(self.commit()["retired"], [image(1)])
        self.error = None
        self.assertEqual(self.commit()["retired"], [])
        self.assertEqual(self.deleted, [image(1)[1]])

    def test_protect_stopped_container_and_alias(self):
        self.used.append(image(1)[1])
        self.assertEqual(self.commit()["retired"], [image(1)])
        self.used.pop()
        self.inventory["another:alias"] = image(1)[1]
        self.assertEqual(self.commit()["retired"], [image(1)])
        self.assertEqual(self.deleted, [])

    def test_protect_manifest_and_retagged_image(self):
        self.extra = [image(1)[0]]
        self.commit()
        self.extra = []
        self.inventory[image(1)[0]] = image(7)[1]
        self.commit()
        self.assertEqual(self.deleted, [])

    def test_pending_recovery_and_mismatched_live_version(self):
        c.save(c.STATE, dict(active="new", pending={"id":"next"}))
        self.assertEqual(self.commit(), self.start)
        c.save(c.STATE, dict(active="new"))
        c.save(c.JOURNAL, {})
        self.assertEqual(self.commit(), self.start)
        c.JOURNAL.unlink()
        self.current = image(5)
        self.commit()
        self.assertEqual(self.deleted, [])

    def test_missing_rollback_and_protected_tags(self):
        del self.inventory[image(2)[0]]
        self.commit()
        self.assertEqual(self.deleted, [])
        for tag in ("local/cirno:0.4-maint", "local/cirno:maint-e0e0e0e0", "other:maint-000000000001"):
            self.assertFalse(c.managed_image([tag, image(1)[1]]))
        self.assertRaises(ValueError, c.rotate_images, dict(stable=[], retired=[["other", "bad"]]),
                          image(2), image(1))

    def test_dry_run_never_mutates(self):
        plan = c.rotate_images(self.start, self.current, image(3))
        self.assertEqual(c.cleanup_images(plan, "new", dry_run=True), [image(1)[0]])
        self.assertEqual(plan["retired"], [image(1)])
        self.assertEqual(self.deleted, [])

    def test_deployment_commit_boundary(self):
        state = dict(active="old", pending=self.pending, seen=[])
        with patch.object(c,"health"), patch.object(c,"production",return_value="ok"), \
             patch.object(c,"snapshot",return_value={}), patch.object(c,"render",return_value="new"), \
             patch.object(c,"inspect",return_value=self.current[1]), patch.object(c,"switch") as switch, \
             patch.object(c,"publish_active") as publish, patch.object(c,"retain_images") as cleanup:
            switch.side_effect = [c.Failure("failed"), None]
            c.deploy(state)
            cleanup.assert_not_called()
            publish.assert_not_called()
            switch.side_effect = None
            def fail_cleanup(*args):
                self.assertFalse(c.JOURNAL.exists())
                self.assertEqual(c.read(c.STATE)["active"], "new")
                raise OSError("disk error")
            cleanup.side_effect = fail_cleanup
            c.deploy(state)
            cleanup.assert_called_once()
            publish.assert_called_once()
            self.assertEqual(c.read(c.STATE)["active"], "new")
            self.assertFalse(c.JOURNAL.exists())
