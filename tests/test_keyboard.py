import unittest
from unittest.mock import Mock, call

from vmpilot import keyboard as k


class KeyboardTest(unittest.TestCase):
    def test_english_symbols_and_case(self):
        self.assertEqual(list(k.plan("aA! /")), [(30,), (42, 30), (42, 2), (57,), (53,)])
        self.assertEqual(list(k.plan("Aa", caps=True)), [(30,), (42, 30)])
        self.assertEqual(len(k.US), 97)

    def test_russian_layout(self):
        self.assertEqual(list(k.plan("Яё.", russian=True)), [(42, 44), (41,), (53,)])
        with self.assertRaises(ValueError):
            list(k.plan("яX", russian=True))

    def test_linux_unicode_sequence(self):
        self.assertEqual(list(k.plan("Я", linux=True)), [(29, 42, 22), (5,), (3,), (33,), (57,)])

    def test_control_characters_and_line_breaks(self):
        self.assertEqual(list(k.plan("\n\t")), [(k.ENTER,), (k.TAB,)])
        with self.assertRaises(ValueError):
            list(k.plan("hello\x1b", linux=True))

    def test_release_modifiers_on_failure(self):
        inputs = Mock()
        inputs.key_press_and_release.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            k.send_chord(inputs, (k.CTRL, k.SHIFT, 22))
        self.assertEqual(inputs.method_calls[-2:], [call.key_release(k.SHIFT), call.key_release(k.CTRL)])
