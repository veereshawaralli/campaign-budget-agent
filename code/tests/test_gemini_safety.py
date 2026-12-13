"""Local safeguards. Never supply a real credential or execute remote generation."""
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from campaign import runner
import live_pilot


class LegacySafety(unittest.TestCase):
    def test_hidden_input_is_not_attempted_when_redirected(self):
        import gemini_pilot as launch
        with patch.object(launch.os,"environ",{}),patch.object(launch.sys.stdin,"isatty",return_value=False),patch.object(
                launch.getpass,"getpass",side_effect=AssertionError),self.assertRaises(ValueError):
            with launch.process_key():
                self.fail("non-interactive prompt")

    def test_key_scope_cleanup_on_error(self):
        import gemini_pilot as launch
        sandbox={}
        with patch.object(launch.os,"environ",sandbox),patch.object(launch.sys.stdin,"isatty",return_value=True),patch.object(
                launch.getpass,"getpass",return_value="inert-test-sentinel"),self.assertRaises(InterruptedError):
            with launch.process_key():
                self.assertEqual(len(sandbox),1)
                raise InterruptedError
        self.assertFalse(sandbox)

    def test_interrupt_waits_for_checkpoint(self):
        from campaign.gemini import finish_before_interrupt
        import signal
        previous=signal.getsignal(signal.SIGINT)
        actions=[]
        with self.assertRaises(KeyboardInterrupt):
            with finish_before_interrupt():
                signal.getsignal(signal.SIGINT)(signal.SIGINT,None)
                actions.append("commit")
        self.assertEqual(actions,["commit"])
        self.assertIs(signal.getsignal(signal.SIGINT),previous)

    def test_prior_hosted_runner_is_disabled(self):
        with tempfile.TemporaryDirectory() as d,patch.object(runner,"Provider",side_effect=AssertionError("legacy transport")):
            with self.assertRaises(ValueError):
                runner.run(Path(__file__).resolve().parents[2]/"dataset","baseline",{"provider":"OpenAI"},Path(d))

    def test_prior_paid_stage_is_disabled(self):
        with patch.object(live_pilot,"check_budget",side_effect=AssertionError("legacy launch")):
            with self.assertRaises(ValueError):
                live_pilot.launch("A")
