"""Controlled baselines. A release touching a hidden block remains deployed locally only."""
import unittest
import controller as c
import publisher as p
import overlay as o
import test_workshop as t


class Projection(unittest.TestCase):
    def test_editor_lines_need_both_anchors_and_no_mask(self):
        view = "top\none\nshared\nthree\nend\n"
        for deployed in ("top\none\nextra\nsecond\nthree\nend\n","top\none\nthree\nend\n"):
            self.assertEqual(o.editable(view,deployed,view.splitlines(True)),[[1,1],[5,5]])
            for word in ["one","shared","three"]:
                with self.assertRaises(o.Conflict) as error:
                    o.align(deployed,view,view.replace(word,"change"))
                self.assertEqual(error.exception.reason,"boundary")
        self.assertEqual(o.editable(view,view,["top",c.HIDDEN,"shared","three","end"]),[[1,1],[3,5]])
        self.assertEqual(o.editable("a\n","a\nextra\n",["a\n"]),[])
        self.assertEqual(o.editable("",view,[]),[])

    def test_ambiguous_anchor_has_distinct_code_and_copies_still_block(self):
        shared = "a\nb\nc\n"*12
        v = "head\n"+shared
        d = "local\n"+shared
        lines = v.splitlines(True)
        lines[18] = "edited\n"
        with self.assertRaises(o.Conflict) as error:
            o.align(d,v,"".join(lines))
        self.assertEqual((error.exception.reason,error.exception.position),("anchor",18))
        with self.assertRaises(p.Blocked) as error:
            o.align("variant\nmiddle\nend\n","regular\nmiddle\nend\n","regular\nmiddle\nregular\n")
        self.assertNotIsInstance(error.exception,o.Conflict)

    def test_separated_changes(self):
        pub="header\none\npublic note\nthree\nlast\n"
        live="header\none\nprivate note\nprivate guard\nthree\nlast\n"
        self.assertEqual(o.align(pub,live,live),pub)
        for a,b in [("header","start"),("last","last\nmore")]:
            self.assertEqual(o.align(pub,live,live.replace(a,b)),pub.replace(a,b))
        for a,b in [("private note","other"),("one","two"),("last","private guard"),
                    ("private guard\n",""),("three","four")]:
            self.assertRaises(p.Blocked,o.align,pub,live,live.replace(a,b))

    def test_no_private_plugin_baseline(self):
        path="plugins/cq/main.py"
        self.assertRaises(p.Blocked,o.project,{path:"original"},{path:"different"},{path:"new"})
        self.assertRaises(p.Blocked,o.project,{path:"original"},{path:"original"},{})
        self.assertRaises(p.Blocked,o.align,"a\nb\n","head\nb\n","first\nhead\nb\n")

    def test_cross_file_copy(self):
        pub={"src/a.rs":"fn public() {}\n","src/b.rs":""}
        live={**pub,"src/a.rs":"fn locally_bound() {}\n"+pub["src/a.rs"]}
        incoming={**live,"src/b.rs":"    fn locally_bound() {}\n"}
        self.assertRaises(p.Blocked,o.project,pub,live,incoming)

    def test_repeated_common_syntax_is_still_rejected(self):
        public = "begin\nreturn None;\ncommon\ninsert here\nlast\n"
        live = "begin\nprivate guard\nreturn None;\nextra\nreturn None;\ncommon\ninsert here\nlast\n"
        with self.assertRaises(o.Conflict) as err:
            o.align(public,live,live.replace("insert here","return None;"))
        self.assertEqual(err.exception.reason,"shared")
        with self.assertRaises(p.Blocked) as hard:
            o.align(public,live,live.replace("insert here","private guard"))
        self.assertNotIsInstance(hard.exception,o.Conflict)
        self.assertNotIn("private guard",str(hard.exception))

    def test_ambiguous_context(self):
        common="one\ntwo\nthree\n"*24
        pub,live="open\n"+common,"hidden\n"+common
        pos=live.find("two",len(live)//2)
        self.assertRaises(p.Blocked,o.align,pub,live,live[:pos]+"edit"+live[pos:])


class Publish(unittest.TestCase):
    def setUp(self):
        self.fx=t.Delivery()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.key="src/main.rs"
        f=self.fx
        self.live=dict(f.old)
        self.live[self.key]="fn local_only() {}\n"+f.old[self.key]
        self.pin_file=p.ROOT/"protected.json"
        self.live_id="a"*12
        self.stage(self.live_id,self.live)
        self.pair=dict(public=dict(version="initial",hash=c.digest(f.old)),
                       live=dict(version=self.live_id,hash=c.digest(self.live)))
        c.save(self.pin_file,self.pair)
        cursor=c.read(p.ROOT/"cursor.json")
        c.save(p.ROOT/"cursor.json",dict(cursor,protected=c.digest(self.pair)))
        self.next(self.live_id,f.version,self.live[self.key]+"fn add_snowflake() {}\n")

    def stage(self,version,files):
        for key,value in files.items():
            path=c.RELEASES/version/key
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(value)

    def next(self,previous,version,value):
        f=self.fx
        f.new=dict(self.live)
        f.new[self.key]=value
        self.stage(version,f.new)
        f.state.update(active=version,publication=dict(
           version=version,hash=c.digest(f.new),base=previous,done=False,
           message="GitHub 等待同步",**t.w.begin(previous)))
        c.save(c.STATE,f.state)

    def test_only_new_changes(self):
        f=self.fx
        self.assertIn("已写入",c.publish_active())
        commit=f.repo.fetch()
        expected=f.old[self.key]+"fn add_snowflake() {}\n"
        self.assertEqual(f.git("show",commit+":"+self.key),expected)
        self.assertEqual(len(f.files()),1)
        self.assertEqual(len(f.prompts),2)
        for text in f.prompts:
            self.assertNotIn("local_only",text)
            self.assertIn("add_snowflake",text)
            self.assertNotIn("main()",text)
        self.assertEqual(c.read(p.ROOT/"cursor.json")["protected"],c.digest(self.pair))
        self.next(f.version,"b"*12,f.new[self.key]+"fn catch_snow() {}\n")
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(f.git("show",f.repo.fetch()+":"+self.key),expected+"fn catch_snow() {}\n")
        for text in f.prompts[2:]:
            self.assertNotIn("local_only",text)
            self.assertNotIn("add_snowflake",text)
            self.assertIn("catch_snow",text)
        self.assertEqual(len(f.files()),2)
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(len(f.files()),2)
        self.assertEqual(len(f.prompts),4)

    def test_overlap_no_push(self):
        f=self.fx
        self.next(self.live_id,f.version,self.live[self.key].replace("local_only","different"))
        self.no_publication()

    def test_two_generations_with_new_plugin_and_test(self):
        f=self.fx
        module="extensions/plugin_lake.py"
        test="extensions/test_plugin_lake.py"
        def save(previous,version,label):
            files=dict(self.live)
            files["extensions/plugins.py"]="import plugin_lake\n"+files["extensions/plugins.py"]
            files[module]="def "+label+"():\n    return True\n"
            files[test]=("import unittest\nimport plugin_lake\nclass Lake(unittest.TestCase):\n"
                         "    def test_hidden_example(self): self.assertTrue(plugin_lake."+label+"())\n")
            self.stage(version,files)
            f.state.update(active=version,publication=dict(version=version,base=previous,done=False,
                          hash=c.digest(files),message="等待同步",**t.w.begin(previous)))
            c.save(c.STATE,f.state)
            return files
        files=save(self.live_id,f.version,"count_snowdrops")
        self.assertIn("已写入",c.publish_active())
        head=f.repo.fetch()
        self.assertEqual(f.git("show",head+":"+module),files[module])
        self.assertEqual(f.git("show",head+":"+test),files[test])
        self.assertEqual(f.git("show",head+":"+self.key),f.old[self.key])
        self.assertEqual(len(f.files()),1)
        self.assertIn("count_snowdrops",str(f.prompts))
        later=save(f.version,"b"*12,"count_snowballs")
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(f.git("show",f.repo.fetch()+":"+module),later[module])
        self.assertEqual(len(f.files()),2)
        self.assertIn("count_snowballs",str(f.prompts))
        for item in ["local_only","test_hidden_example","private chat"]:
            self.assertNotIn(item,str(f.prompts))
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(len(f.files()),2)

    def no_publication(self):
        self.assertIn("同步未确认",c.publish_active())
        self.assertFalse(self.fx.files())
        self.fx.ask.assert_not_called()
        self.assertEqual(self.fx.repo.fetch(),self.fx.start)

    def test_config_and_base(self):
        self.pin_file.unlink()
        self.no_publication()
        c.save(self.pin_file,dict(self.pair,unknown={}))
        self.no_publication()
        c.save(self.pin_file,self.pair)
        self.fx.state["publication"]["base"]="stale"
        c.save(c.STATE,self.fx.state)
        self.no_publication()

    def test_missing_pin(self):
        path=p.ROOT/"cursor.json"
        cursor=c.read(path)
        del cursor["protected"]
        c.save(path,cursor)
        self.no_publication()
        self.pin_file.unlink()
        self.no_publication()

    def test_no_note_when_disabled(self):
        f=self.fx
        f.set_switch(False)
        del f.state["publication"]["note"]
        c.save(c.STATE,f.state)
        self.assertIn("已同步",c.publish_active())
        self.assertNotIn("local_only",f.git("show",f.repo.fetch()+":"+self.key))
        self.assertFalse(f.files())
        f.ask.assert_not_called()


if __name__=="__main__":
    unittest.main()
