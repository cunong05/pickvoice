import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pickvoice import Session, twiml  # noqa: E402


class PickVoiceTest(unittest.TestCase):
    def setUp(self):
        self.s = Session()

    def test_check_stock_reads_database(self):
        out = self.s.respond("Check black pants size 32")
        self.assertIn("14 available in bin B3", out)

    def test_unknown_item_never_invents(self):
        out = self.s.respond("Check purple hat size 9")
        self.assertIn("could not match", out)

    def test_reserve_needs_confirmation(self):
        out = self.s.respond("Reserve two black pants size 32 for order A17")
        self.assertIn("Say yes to confirm", out)
        self.assertEqual(self.s.inv.tasks, [])
        out = self.s.respond("yes")
        self.assertIn("Picking task created", out)
        self.assertEqual(len(self.s.inv.tasks), 1)
        item = self.s.inv.find("black pants size 32")
        self.assertEqual(item.available, 12)

    def test_cancel_writes_nothing(self):
        self.s.respond("Reserve two black pants size 32")
        self.s.respond("no")
        self.assertEqual(self.s.inv.tasks, [])

    def test_reserve_more_than_stock_refused(self):
        out = self.s.respond("Reserve twenty grey jacket size L")
        self.assertIn("cannot reserve", out)

    def test_count_and_damage(self):
        out = self.s.respond("Bin B3 count is eleven")
        self.assertIn("to 11", out)
        self.s.respond("yes")
        out = self.s.respond("Report one damaged black pants size 32")
        self.assertIn("Say yes", out)
        out = self.s.respond("yes")
        self.assertIn("10 left", out)

    def test_relay_messages_and_dtmf(self):
        greeting = self.s.handle({"type": "setup"})
        self.assertEqual(greeting[0]["type"], "text")
        self.s.handle({"type": "prompt",
                       "voicePrompt": "Reserve one white shirt size M"})
        out = self.s.handle({"type": "dtmf", "digit": "1"})
        self.assertIn("Done", out[0]["token"])
        self.assertEqual(self.s.handle({"type": "interrupt"}), [])

    def test_twiml(self):
        xml = twiml("wss://example.com/ws")
        self.assertIn("ConversationRelay", xml)
        self.assertIn("wss://example.com/ws", xml)


if __name__ == "__main__":
    unittest.main()
