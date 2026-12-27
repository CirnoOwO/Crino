"""Synthetic data only. Test both sides of the maintenance model boundary."""
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import controller as c

PATH = "src/main.rs"
VALUE = "synthetic" + "_test_value"
LINE = "api_key = " + repr(VALUE)
TEXT = "head\n" + LINE + "\nold\nlast\n"


def edit(old, new):
    return dict(file=PATH, before=old, after=new)


def read(first,last):
    return dict(edits=[],reads=[dict(file=PATH, first=first, last=last)])


def edits(*changes):
    return dict(panel=dict(mode="internal",keys=[]),
                edits=list(changes),summary="done")


class Redaction(unittest.TestCase):
    def simulate(self,text,*steps):
        stream = io.StringIO()
        with patch.object(c,"research",return_value=""), patch.object(c,"ask",side_effect=steps) as ask, \
                redirect_stdout(stream):
            files,diff,_ = c.generate({PATH:text},"调整提示语")
        prompts = [call.args[0] for call in ask.call_args_list]
        for output in [*prompts,stream.getvalue(),diff]:
            self.assertNotIn(VALUE,output)
        return files[PATH],diff,prompts,stream.getvalue()

    def test_retry_unsafe_fixture(self):
        number="42"*3
        unsafe='mentioned.push_at("'+number+'");'
        safe='mentioned.push_at("2");'
        result,diff,prompts,log=self.simulate("old",read(1,1),edits(edit("old",unsafe)),edits(edit("old",safe)))
        self.assertEqual(result,safe)
        self.assertIn("隐私预检",prompts[-1])
        self.assertIn("候选 src/main.rs 第 1 行",prompts[-1])
        for text in [diff,log,*prompts]:
            self.assertNotIn(number,text)

    def test_neighbor_edits_and_diff(self):
        result,diff,prompts,log = self.simulate(TEXT, read(1,4), edits(edit("old","new")))
        self.assertIn(LINE,result)
        self.assertIn("head\n"+c.HIDDEN+"\nold\nlast",prompts[1])
        self.assertIn(c.HIDDEN,diff)
        self.assertIn("+new",diff)
        self.assertIn(PATH,log)
        self.assertIn("[2]",log)
        self.assertNotIn(LINE,log)

    def test_overlap_and_guessed_substrings(self):
        for old,new in [(VALUE,"other"),("api_key","other"),(LINE,""),("head\n","joined"),
                        (c.HIDDEN,"other"),("head",c.HIDDEN),("old",LINE)]:
            with self.subTest(old=old), self.assertRaises(c.Failure):
                c.check_edits({PATH:TEXT},[edit(old,new)])

    def test_split_insertion_is_rejected(self):
        with self.assertRaises(c.Failure):
            c.check_edits({PATH:"first second"},[edit("first","api_key ="),edit("second",VALUE)])

    def test_block_slice_and_index(self):
        begin = "-----BEGIN " + "PRIVATE KEY-----"
        end = begin.replace("BEGIN","END")
        text = "\n".join([begin,"fn "+VALUE+"() {}",end,"old"]+["padding"]*350)
        result,_,prompts,_ = self.simulate(text,read(2,4),edits(edit("old","new")))
        self.assertIn(VALUE,result)
        self.assertIn("from 2 ---\n"+c.HIDDEN+"\n"+c.HIDDEN+"\nold",prompts[1])
        self.assertEqual(c.source_view(begin+"\n"+VALUE)[0], c.HIDDEN+"\n"+c.HIDDEN)

    def test_multiline_and_other_formats(self):
        for raw in ["token =\n"+repr(VALUE), 'password = """\n'+VALUE+'\n"""',
                    '{"cookie":"'+VALUE+'"}',"Bearer "+VALUE,
                    "gh"+"p_"+VALUE, "/skd"+"login "+VALUE]:
            view,_ = c.source_view(raw)
            self.assertNotIn(VALUE,view)
            self.assertEqual(view.splitlines(),[c.HIDDEN]*len(raw.splitlines()))
        self.assertEqual(c.source_view(LINE+"\r\nok")[0],c.HIDDEN+"\r\nok")

    def test_retry_replaces_rejected_batch(self):
        result,_,prompts,_ = self.simulate(TEXT, read(1,4),
            edits(edit("head","unwanted"),edit(c.HIDDEN,"other")),
            edits(edit("old","new")))
        self.assertEqual(result,TEXT.replace("old","new"))
        self.assertIn("未应用任何改动",prompts[2])

    def test_repeated_protected_edits_stall(self):
        steps = [read(1,4)]+[edits(edit(c.HIDDEN,"other"))]*c.NO_PROGRESS
        with patch.object(c,"research",return_value=""), patch.object(c,"ask",side_effect=steps) as ask, \
                redirect_stdout(io.StringIO()), self.assertRaises(c.Stalled):
            c.generate({PATH:TEXT},"调整提示语")
        self.assertEqual(ask.call_count,len(steps))

    def test_qq_samples_do_not_block_safe_neighbors(self):
        text = 'let token = inner.next_token;\nold\nassert_eq!("/skd'+'login example", "demo");\n'
        result,diff,_,_ = self.simulate(text,read(1,3),edits(edit("old","new")))
        self.assertEqual(result,text.replace("old","new"))
        self.assertEqual(diff.count(c.HIDDEN),2)
        self.assertNotIn("inner.next_token",diff)

    def test_summary_guard(self):
        steps = [read(1,4),edits(edit("old","new"))|dict(summary=LINE)]
        with patch.object(c,"research",return_value=""), patch.object(c,"ask",side_effect=steps), \
                redirect_stdout(io.StringIO()):
            files,diff,summary = c.generate({PATH:TEXT},"调整提示语")
        self.assertIn("摘要已隐藏",summary)
        self.assertNotIn(VALUE,summary+diff)
        self.assertIn(LINE,files[PATH])
