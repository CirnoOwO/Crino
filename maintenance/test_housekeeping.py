"""Synthetic fixtures only. Never contact Docker, QQ or the publisher."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import controller as c
import retention as r


def key(n):
    return f"{n:012x}"


def pair(n):
    return ["local/cirno:maint-"+key(n), f"sha256:{n:064x}"]


class Housekeeping(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.enterContext(patch.multiple(c,ROOT=root,STATE=root/"state.json",JOURNAL=root/"rollback.json",
            RELEASES=root/"releases",COMPOSE=root/"compose.yaml",ACTIVE_JOB=None,
            live_image=Mock(return_value=pair(20)),run=Mock(side_effect=AssertionError("Docker"))))
        self.bound = set()
        self.enterContext(patch.multiple(r, mounts=lambda:self.bound.copy(),_last=None,_retry=0))
        self.enterContext(patch.object(c.feed,"emit"))
        self.now = time.time()
        self.state = {"active":key(20)}
        c.save(c.STATE,self.state)
        c.save(root/"image-history.json",dict(stable=[pair(20),pair(19),pair(18)],retired=[]))
        c.COMPOSE.touch()
        c.RELEASES.mkdir()
        (c.RELEASES/key(20)).mkdir()
        (root/"publish").mkdir()
        (root/"publish/lock").touch()
        c.save(root/"publish/cursor.json",{"version":key(1)})
        self.cache=root/"target/debug"
        self.cache.mkdir(parents=True)
        (self.cache/"cirno").write_bytes(b"test")
        self.size=r.usage(self.cache,set())[0]

    def age(self,p,days):
        t=self.now-days*r.DAY
        for x in [*p.rglob("*"),p]:
            os.utime(x,(t,t))

    def source(self,n):
        p=c.RELEASES/key(n)
        p.mkdir()
        for name in r.SOURCE:
            (p/name).touch()
        self.age(p,30-n)
        return p

    def test_cache_soft_limit_and_mount(self):
        with patch.object(r,"CACHE",self.size):
            self.assertEqual(r.sweep(dry_run=False)["cache"],0)
        with patch.object(r,"CACHE",self.size-1):
            self.assertEqual(r.sweep()["cache"],1)
            self.assertTrue(self.cache.exists())
            self.bound.add(self.cache.parent)
            self.assertEqual(r.sweep(dry_run=False)["cache"],0)
            self.bound.clear()
            self.assertEqual(r.sweep(dry_run=False)["cache"],1)
            self.assertFalse(self.cache.exists())
            self.assertTrue(self.cache.parent.exists())

    def test_cargo_hardlinks(self):
        os.link(self.cache/"cirno",self.cache/"binary")
        self.assertEqual(r.usage(self.cache,set())[0],self.size)
        os.link(self.cache/"binary",c.ROOT/"outside")
        self.assertIsNone(r.usage(self.cache,set()))
        with patch.object(r,"CACHE",1):
            self.assertEqual(r.sweep(dry_run=False)["cache"],0)
        self.assertTrue(self.cache.exists())

    def test_no_gc_during_build_pending_pause_or_rollback(self):
        with patch.object(r,"CACHE",1),patch.object(c,"ACTIVE_JOB",object()):
            self.assertEqual(r.sweep(dry_run=False)["skipped"],"busy")
        for other in (dict(pending=dict(expires=self.now+60)),dict(paused=True),dict(job=True),
                      dict(publication=dict(done=False))):
            c.save(c.STATE,dict(self.state,**other))
            self.assertEqual(r.sweep(dry_run=False)["skipped"],"busy")
        c.save(c.STATE,self.state)
        c.JOURNAL.touch()
        self.assertEqual(r.sweep(dry_run=False)["skipped"],"busy")
        self.assertTrue(self.cache.exists())

    def test_ten_plus_pins(self):
        trees={n:self.source(n) for n in range(1,20)}
        self.bound.add(trees[2]/"plugins")
        backup=c.ROOT/"before-test"
        backup.mkdir()
        (backup/"compose.yaml").write_text("releases/"+key(3)+"/plugins")
        (trees[4]/"src").unlink()
        (trees[4]/"src").symlink_to(self.cache)
        report=r.sweep(dry_run=False)
        self.assertEqual(report["snapshots"],6)
        self.assertEqual([n for n,p in trees.items() if p.exists()],[1,2,3,4,*range(11,20)])
        self.assertTrue(self.cache.exists())

    def test_temporary(self):
        for name in ("tmp12345678","tmpaaaa1111","backup-test","tmp-otherdir"):
            p=c.ROOT/name
            p.mkdir()
            self.age(p,4)
        (c.ROOT/"tmpaaaa1111/state.json").touch()
        (c.ROOT/"tmpnew12345").mkdir()
        self.assertEqual(r.sweep(dry_run=False)["temporary"],1)
        self.assertFalse((c.ROOT/"tmp12345678").exists())
        self.assertTrue((c.ROOT/"tmpaaaa1111/state.json").exists())

    def test_cancel_or_expire_and_image_identity(self):
        tree=self.source(5)
        with patch.object(c,"run",return_value=pair(5)[1]):
            r.record(key(5),pair(5)[0])
        r.record(key(5),expires=int(self.now)+1800)
        self.assertEqual(r.sweep(dry_run=False)["snapshots"],0)
        c.save(c.STATE,dict(self.state,pending={"id":key(5),"expires":int(self.now)+1800}))
        def cleanup(q,v,dry_run):
            self.assertEqual(q["retired"],[pair(5)])
            self.assertFalse(dry_run)
            q["retired"].clear()
            return [pair(5)[0]]
        with patch.object(r.time,"time",return_value=self.now+2*r.DAY),patch.object(c,"cleanup_images",cleanup):
            self.assertEqual(r.sweep(dry_run=False)["images"],1)
        self.assertFalse(tree.exists())
        self.assertNotIn("pending",c.read(c.STATE))
        self.assertFalse(r.ledger()[1])

    def test_success_and_failures(self):
        r.record(key(9))
        c.track_candidate(key(9),committed=True)
        self.assertFalse(r.ledger()[1])
        with patch.object(r,"record",side_effect=OSError):
            c.track_candidate(key(8),pair(8)[0])
        with patch.object(r,"sweep",side_effect=OSError):
            r.scheduled((1,key(20)))
            self.assertIsNone(r._last)
            self.assertGreater(r._retry,time.monotonic())

    def test_serial_and_daily(self):
        pool,task=Mock(),Mock()
        task.done.return_value=False
        running=[task]
        r.poll(pool,running)
        pool.submit.assert_not_called()
        task.done.return_value=True
        with patch.object(r.time,"time",return_value=0):
            r.poll(pool,running)
            self.assertIs(running[0],pool.submit.return_value)
            r._last=pool.submit.call_args.args[1]
            r.poll(pool,running)
            self.assertEqual(pool.submit.call_count,1)
            c.save(c.STATE,dict(active=key(21)))
            r.poll(pool,running)
            self.assertEqual(pool.submit.call_count,2)
            r._last=pool.submit.call_args.args[1]
        with patch.object(r.time,"time",return_value=20*3600):
            r.poll(pool,running)
            self.assertEqual(pool.submit.call_count,3)
