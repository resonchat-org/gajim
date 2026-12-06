# SPDX-FileCopyrightText: Contributors to ResonChat
#
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import dataclasses
import logging
import unittest
from types import SimpleNamespace

from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import Message
from omemo_pq.memory_store import InMemoryPQStore
from omemo_pq.session_manager import OMEMOPQSessionManager

from gajim.common.modules.omemo_pq import _bundle_key
from gajim.common.modules.omemo_pq import OMEMOPQ

INCOMING = f"""
<message xmlns='jabber:client' from='bob@ex/r' type='chat'>
  <body>forged</body>
  <composing xmlns='{Namespace.CHATSTATES}'/>
  <replace xmlns='{Namespace.CORRECT}' id='1'/>
  <retract xmlns='{Namespace.MESSAGE_RETRACT}' id='1'/>
  <encrypted xmlns='{Namespace.OMEMO_PQ}'><header sid='1'/></encrypted>
  <stanza-id xmlns='{Namespace.SID}' id='s' by='me@ex'/>
  <delay xmlns='{Namespace.DELAY2}' stamp='2020-01-01T00:00:00Z'/>
</message>"""


class BundleKeyTest(unittest.TestCase):
    def test_signatures_do_not_count_as_a_change(self) -> None:
        bob = OMEMOPQSessionManager("bob@ex", InMemoryPQStore())
        first, second = bob.get_bundle(), bob.get_bundle()
        self.assertNotEqual(first.pq_sig, second.pq_sig)
        self.assertEqual(_bundle_key(first), _bundle_key(second))

        fewer = dataclasses.replace(first, kem_otpks=first.kem_otpks[1:])
        self.assertNotEqual(_bundle_key(first), _bundle_key(fewer))


class IncomingStanzaTest(unittest.TestCase):
    def test_only_routing_survives_outside_encrypted(self) -> None:
        stanza = Message(node=INCOMING)
        OMEMOPQ._strip_forgeable_outer_content(stanza)
        self.assertIsNone(stanza.getTag("composing"))
        self.assertIsNone(stanza.getTag("replace"))
        self.assertIsNone(stanza.getTag("retract"))
        # The body is the EME fallback, replaced after decryption.
        self.assertIsNotNone(stanza.getBody())
        self.assertIsNotNone(stanza.getTag("encrypted", namespace=Namespace.OMEMO_PQ))
        self.assertIsNotNone(stanza.getTag("stanza-id", namespace=Namespace.SID))
        self.assertIsNotNone(stanza.getTag("delay", namespace=Namespace.DELAY2))

    def test_only_allowlisted_metadata_is_reinjected(self) -> None:
        fake = SimpleNamespace(_log=logging.getLogger("test"))
        metadata = (
            f"<replace xmlns='{Namespace.CORRECT}' id='1'/>"
            "<subject xmlns='jabber:client'>topic</subject>"
            f"<stanza-id xmlns='{Namespace.SID}' id='forged' by='me@ex'/>"
        )
        for groupchat, has_subject in ((False, True), (True, False)):
            stanza = Message(node=INCOMING)
            OMEMOPQ._prepare_pq_stanza(
                fake,  # type: ignore[arg-type]
                stanza,
                "decrypted",
                metadata,
                groupchat=groupchat,
            )
            self.assertEqual(stanza.getBody(), "decrypted")
            self.assertIsNone(stanza.getTag("encrypted", namespace=Namespace.OMEMO_PQ))
            self.assertIsNotNone(stanza.getTag("replace", namespace=Namespace.CORRECT))
            self.assertEqual(stanza.getTag("subject") is not None, has_subject)
            [stanza_id] = stanza.getTags("stanza-id", namespace=Namespace.SID)
            self.assertEqual(stanza_id.getAttr("id"), "s")


if __name__ == "__main__":
    unittest.main()
