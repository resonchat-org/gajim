# SPDX-FileCopyrightText: Contributors to Gajim <https://gajim.org/>
#
# SPDX-License-Identifier: GPL-3.0-only

import unittest

from gi.repository import GLib

from gajim.common.util.text import first_user_message_line


class Test(unittest.TestCase):
    def test_first_user_message_line(self) -> None:
        escaped_rbracket = GLib.markup_escape_text(">")

        test_cases = [
            ("Hello World", None, "Hello World"),
            ("Hello \n World", None, "Hello"),
            (" Hello \n World", None, "Hello"),
            ("/me Hello" + "\n" + "World", None, "/me Hello"),
            ("/me Hello" + "\n" + "World", "Alice", "<i>* Alice Hello</i>"),
            (" /me Hello" + "\n" + "World", "Alice", "/me Hello"),
            ("> Hello" + "\n" + "World", None, "World"),
            ("> Hello" + "\n" + " World", None, "World"),
            ("> Hello" + "\n" + "/me World", None, "/me World"),
            (" > Hello" + "\n" + "/me World", None, f"{escaped_rbracket} Hello"),
            ("\n" + "> Hello" + "\n" + "/me World", None, "/me World"),
            ("```\nCode\n```", None, "Code snippet"),
            (" ```\nCode\n```", None, "```"),
        ]

        for message, nickname, expected in test_cases:
            with self.subTest(message=message, nickname=nickname):
                self.assertEqual(
                    first_user_message_line(message, nickname=nickname),
                    expected,
                )


if __name__ == "__main__":
    unittest.main()
