# SPDX-FileCopyrightText: Contributors to ResonChat
#
# SPDX-License-Identifier: AGPL-3.0-only
"""PQ OMEMO2 encryption and session management."""

from __future__ import annotations

from typing import Any
from typing import cast

import datetime as dt
from collections.abc import Callable
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

from gi.repository import GLib
from nbxmpp.const import Affiliation
from nbxmpp.errors import is_error
from nbxmpp.exceptions import StanzaDecrypted
from nbxmpp.modules.delay import parse_delay
from nbxmpp.modules.omemo_pq import create_omemo_pq_message
from nbxmpp.modules.omemo_pq import get_key_transport_message
from nbxmpp.modules.omemo_pq import MAX_DEVICES
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.protocol import Node
from nbxmpp.protocol import NodeProcessed
from nbxmpp.structs import EMEData
from nbxmpp.structs import EncryptionData
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import OMEMOPQAuth
from nbxmpp.structs import OMEMOPQBundle as WireBundle
from nbxmpp.structs import OMEMOPQMessage as WireMessage
from nbxmpp.structs import StanzaHandler
from nbxmpp.task import Task
from omemo_pq import classical_fingerprint
from omemo_pq.const import OMEMOTrust
from omemo_pq.exceptions import BrokenSession
from omemo_pq.exceptions import DecryptionFailed
from omemo_pq.exceptions import DuplicateMessage
from omemo_pq.exceptions import KeyExchangeMessage
from omemo_pq.exceptions import MessageNotForDevice
from omemo_pq.exceptions import PqAuthFailed
from omemo_pq.exceptions import PqIdentityChanged
from omemo_pq.exceptions import SelfMessage
from omemo_pq.session_manager import OMEMOPQSessionManager
from omemo_pq.structs import OMEMOPQBundle
from omemo_pq.structs import OMEMOPQConfig
from omemo_pq.structs import OMEMOPQMessage
from omemo_pq.structs import PqAuthSignature
from omemo_pq.structs import PreKey
from omemo_pq.uri import build_omemo_pq_uri_params

from gajim.common import app
from gajim.common import configpaths
from gajim.common import ged
from gajim.common import types
from gajim.common.const import EncryptionInfoMsg
from gajim.common.const import Trust
from gajim.common.const import XmppUriQuery
from gajim.common.events import EncryptionInfo
from gajim.common.events import MessageAcknowledged
from gajim.common.events import MucAdded
from gajim.common.events import MucDiscoUpdate
from gajim.common.events import SignedIn
from gajim.common.i18n import _
from gajim.common.modules.base import BaseModule
from gajim.common.modules.contacts import BareContact
from gajim.common.modules.contacts import GroupchatContact
from gajim.common.modules.contacts import GroupchatParticipant
from gajim.common.modules.util import as_task
from gajim.common.modules.util import CryptoModule
from gajim.common.modules.util import delete_nodes
from gajim.common.modules.util import event_node
from gajim.common.modules.util import PublicKeyData
from gajim.common.storage.omemo_pq import OMEMOPQStorage
from gajim.common.structs import OutgoingMessage
from gajim.common.util.decorators import cache_with_ttl
from gajim.common.util.decorators import event_filter
from gajim.common.util.text import format_fingerprint
from gajim.common.util.uri import parse_uri
from gajim.common.util.uri import XmppIri

PQ_PROTOCOL = "PQ-OMEMO2"

# Quiet period before pending empty replies / a bundle republish go out, so a
# MAM catch-up or a burst of kex messages costs one stanza each.
FLUSH_DELAY_SECONDS = 3

# Routing / transport the server must read; everything else is removed from
# the outer stanza on send (proto §4.7). EME is added by nbxmpp.
OUTER_NODE_WHITELIST = [
    ("no-store", Namespace.HINTS),
    ("store", Namespace.HINTS),
    ("no-copy", Namespace.HINTS),
    ("no-permanent-store", Namespace.HINTS),
    ("origin-id", Namespace.SID),
    ("request", Namespace.RECEIPTS),
    ("markable", Namespace.CHATMARKERS),
    ("x", Namespace.MUC_USER),
    # XEP-0490 server assist is addressed to our own server.
    ("displayed", Namespace.MDS),
]

# Encrypted inside SCE <content> on send (every instance).
SCE_INNER_TAGS = [
    ("received", Namespace.RECEIPTS),
    ("active", Namespace.CHATSTATES),
    ("gone", Namespace.CHATSTATES),
    ("inactive", Namespace.CHATSTATES),
    ("paused", Namespace.CHATSTATES),
    ("composing", Namespace.CHATSTATES),
    ("received", Namespace.CHATMARKERS),
    ("displayed", Namespace.CHATMARKERS),
    ("acknowledged", Namespace.CHATMARKERS),
    ("replace", Namespace.CORRECT),
    ("reply", Namespace.REPLY),
    ("fallback", Namespace.FALLBACK),
    ("reactions", Namespace.REACTIONS),
    ("retract", Namespace.MESSAGE_RETRACT_1),
    ("x", Namespace.X_OOB),
    ("html", Namespace.XHTML_IM),
    ("securitylabel", Namespace.SECLABEL),
    ("subject", None),
    ("thread", None),
    ("Description", Namespace.RDF),
]

# Decrypted <content> children put back on the stanza for Gajim's handlers.
# Anything else (delay, muc#user, occupant-id, stanza-id, ...) would let the
# sender forge transport facts, so it is dropped.
_REINJECT_TAGS = frozenset(
    (tag, ns or Namespace.CLIENT)
    for tag, ns in [*SCE_INNER_TAGS, ("file-sharing", Namespace.SFS)]
)

# On a received PQ message nothing outside <encrypted> is believed except
# routing (proto §4.7.1): drop outer copies of every content element. A tag of
# None drops the whole namespace.
_FORGEABLE_OUTER_TAGS = [
    *SCE_INNER_TAGS,
    (None, Namespace.CHATSTATES),
    ("retract", Namespace.MESSAGE_RETRACT),
    ("moderate", Namespace.MESSAGE_MODERATE),
    ("moderate", Namespace.MESSAGE_MODERATE_1),
    ("apply-to", Namespace.FASTEN),
    ("attention", Namespace.ATTENTION),
    ("unstyled", Namespace.STYLING),
    ("file-sharing", Namespace.SFS),
    ("x", Namespace.CONFERENCE),
    ("moderated", Namespace.MESSAGE_RETRACT_1),
    ("moderated", Namespace.MESSAGE_MODERATE),
    ("moderated", Namespace.MESSAGE_MODERATE_1),
    ("reference", "urn:xmpp:reference:0"),
    ("query", Namespace.DISCO_ITEMS),
]

# Sent encrypted by a PQ peer; in the clear in a PQ chat they are the server's
# word, not the contact's (monocles isUnauthenticatedMetadata).
_UNAUTHENTICATED_METADATA = [
    (None, Namespace.CHATSTATES),
    (None, Namespace.REACTIONS),
    ("received", Namespace.RECEIPTS),
    ("received", Namespace.CHATMARKERS),
    ("displayed", Namespace.CHATMARKERS),
]


@dataclass
class OMEMOPQPublicKeyData(PublicKeyData):
    device_id: int
    public_key: bytes
    hybrid_fingerprint: str | None

    def pretty_fingerprint(self, wrap: bool = True) -> str:
        fp = self.hybrid_fingerprint or self.fingerprint
        return format_fingerprint(fp, PQ_PROTOCOL, wrap=wrap)


def _wire_to_lib_bundle(wire: WireBundle) -> OMEMOPQBundle:
    def pk(d: dict) -> PreKey:
        return {
            "id": int(d["id"]),
            "key": bytes(d["key"]),  # type: ignore[arg-type]
            "sig": bytes(d["sig"]) if d.get("sig") else None,
        }

    return OMEMOPQBundle(
        device_id=wire.device_id,
        ik=wire.ik,
        spk=pk(wire.spk),  # type: ignore[arg-type]
        spk_signature=wire.spk_signature,
        otpks=[pk(p) for p in wire.otpks],  # type: ignore[arg-type]
        kem_spk=pk(wire.kem_spk),  # type: ignore[arg-type]
        kem_otpks=[pk(p) for p in wire.kem_otpks],  # type: ignore[arg-type]
        pq_ik=wire.pq_ik,
        pq_sig=wire.pq_sig,
        ik_sig=wire.ik_sig,
    )


def _bundle_key(bundle: OMEMOPQBundle) -> tuple[Any, ...]:
    def keys(prekeys: list[PreKey]) -> frozenset[tuple[int, bytes]]:
        return frozenset((int(p["id"]), bytes(p["key"])) for p in prekeys)

    # Signatures are randomized (XEdDSA, ML-DSA): compare the keys only.
    return (
        bundle.ik,
        bundle.pq_ik,
        int(bundle.spk["id"]),
        bytes(bundle.spk["key"]),
        int(bundle.kem_spk["id"]),
        bytes(bundle.kem_spk["key"]),
        keys(bundle.otpks),
        keys(bundle.kem_otpks),
    )


def _lib_to_wire_bundle(bundle: OMEMOPQBundle) -> WireBundle:
    return WireBundle(
        device_id=bundle.device_id,
        ik=bundle.ik,
        spk=bundle.spk,  # type: ignore[arg-type]
        spk_signature=bundle.spk_signature,
        otpks=bundle.otpks,  # type: ignore[arg-type]
        kem_spk=bundle.kem_spk,  # type: ignore[arg-type]
        kem_otpks=bundle.kem_otpks,  # type: ignore[arg-type]
        pq_ik=bundle.pq_ik,
        pq_sig=bundle.pq_sig,
        ik_sig=bundle.ik_sig,
    )


def _lib_to_wire_message(msg: OMEMOPQMessage) -> WireMessage:
    pq_auth = None
    if msg.pq_auth is not None:
        pq_auth = OMEMOPQAuth(
            pq_ik=msg.pq_auth.pq_ik,
            pq_sig=msg.pq_auth.pq_sig,
            ik_sig=msg.pq_auth.ik_sig,
        )
    return WireMessage(
        sid=msg.sid,
        keys=msg.keys,
        payload=msg.payload,
        commit=msg.commit,
        pq_auth=pq_auth,
        entries=tuple(msg.entries),
    )


def _wire_to_lib_message(wire: WireMessage) -> OMEMOPQMessage:
    pq_auth = None
    if wire.pq_auth is not None:
        pq_auth = PqAuthSignature(
            pq_ik=wire.pq_auth.pq_ik,
            pq_sig=wire.pq_auth.pq_sig,
            ik_sig=wire.pq_auth.ik_sig,
        )
    return OMEMOPQMessage(
        sid=wire.sid,
        keys=dict(wire.keys),
        payload=wire.payload,
        commit=wire.commit,
        pq_auth=pq_auth,
        entries=list(wire.entries),
    )


class OMEMOPQ(BaseModule, CryptoModule):
    def __init__(self, client: types.Client) -> None:
        BaseModule.__init__(self, client)
        self.handlers = [
            # Before both OMEMO stacks (priority 9) pick a side.
            StanzaHandler(
                name="message",
                callback=self._reject_dual_stack,
                ns=Namespace.OMEMO_PQ,
                priority=8,
            ),
            StanzaHandler(
                name="message",
                callback=self._message_received,
                ns=Namespace.OMEMO_PQ,
                priority=9,
            ),
            # Before nbxmpp parses receipts, markers, chatstates (priority 15).
            StanzaHandler(
                name="message",
                callback=self._drop_plaintext_metadata,
                priority=8,
            ),
        ]
        self._register_pubsub_handler(self._devicelist_notification_received)
        self.register_events(
            [
                ("signed-in", ged.CORE, self._on_signed_in),
                ("muc-disco-update", ged.PREGUI, self._on_muc_disco_update),
                ("muc-added", ged.PREGUI, self._on_muc_added),
            ]
        )
        self.allow_groupchat = True
        self._own_jid_str = self._client.jid.bare
        data_dir = Path(configpaths.get("MY_DATA"))
        db_path = data_dir / f"omemo_pq_{self._own_jid_str}.db"
        self._storage = OMEMOPQStorage(self._account, db_path, self._log)
        self._backend = OMEMOPQSessionManager(
            self._own_jid_str, self._storage, OMEMOPQConfig(), self._account
        )
        self._backend.register_signal("republish-bundle", self._on_bundle_changed)
        self._omemo_groupchats: set[str] = set()
        # (jid, device) healed this connection; heal at most once each.
        self._heal_attempts: set[tuple[str, int]] = set()
        # (jid, device) told about a pq-ik change; once per app run, like monocles.
        self._identity_change_notified: set[tuple[str, int]] = set()
        self._pending_key_transport_replies: set[tuple[str, int]] = set()
        self._bundle_dirty = False
        self._flush_source: int | None = None
        self._bundle_publish_allowed = False
        app.settings.connect_signal(
            "omemo_pq_enabled", self._on_enabled_changed, self._account
        )

    @event_filter(["account"])
    def _on_signed_in(self, _event: SignedIn) -> None:
        self._heal_attempts.clear()
        if self._is_pq_enabled():
            self._sync_own_devices()

    def _on_enabled_changed(self, enabled: bool, *args: Any) -> None:
        if enabled and self._client.state.is_available:
            self._sync_own_devices()

    def _sync_own_devices(self) -> None:
        self._bundle_publish_allowed = False
        self._bundle_dirty = False
        self._publish_bundle_if_changed(callback=self._on_bundle_checked)
        if self._pending_key_transport_replies:
            self._schedule_flush()
        self._check_device_id_collision()

    def _on_bundle_checked(self, task: Task) -> None:
        if (
            task.state.is_cancelled
            or not self._client.state.is_available
            or not self._is_pq_enabled()
        ):
            return
        result = task.get_result()
        if isinstance(result, Exception):
            self._log.warning("PQ bundle reconciliation failed: %s", result)
        self._request_devicelist()
        if self._bundle_dirty and self._bundle_publish_allowed:
            self._schedule_flush()

    def _check_device_id_collision(self) -> None:
        pq_id = self.backend.get_our_device()
        try:
            classic_id = self._client.get_module("OMEMO").backend.get_our_device()
        except Exception:
            return
        if pq_id == classic_id:
            self._log.warning(
                "PQ device id %s collides with classic OMEMO device id", pq_id
            )

    def _is_pq_enabled(self) -> bool:
        return app.settings.get_account_setting(self._account, "omemo_pq_enabled")

    @event_filter(["account"])
    def _on_muc_disco_update(self, event: MucDiscoUpdate) -> None:
        before = self._is_omemo_groupchat(event.jid)
        self._check_if_omemo_capable(event.jid)
        after = self._is_omemo_groupchat(event.jid)
        if not before and after:
            self._set_group_members(event.jid)

    @event_filter(["account"])
    def _on_muc_added(self, event: MucAdded) -> None:
        client = app.get_client(event.account)
        contact = client.get_module("Contacts").get_contact(event.jid)
        if not isinstance(contact, GroupchatContact):
            return
        contact.disconnect_all_from_obj(self)
        contact.connect("room-joined", self._on_room_joined)
        contact.connect("user-affiliation-changed", self._on_affiliation_change)
        contact.connect("room-affiliation-changed", self._on_affiliation_change)
        contact.connect("room-affiliations-complete", self._on_affiliation_change)

    def _on_room_joined(self, contact: GroupchatContact, _signal_name: str) -> None:
        self._check_if_omemo_capable(contact.jid)

    def _on_affiliation_change(
        self, contact: GroupchatContact, _signal_name: str, *args: Any
    ) -> None:
        if not self._is_omemo_groupchat(contact.jid):
            return
        self._set_group_members(contact.jid)

    def _set_group_members(self, muc_jid: JID) -> None:
        """Member-or-higher real JIDs, offline and online, without our own
        account and domain JIDs (monocles MucOptions.getMembers).
        """
        affiliations = self._client.get_module("MUC").get_affiliations(muc_jid)
        candidates: set[JID] = set()
        candidates.update(*affiliations.values())
        room = self._client.get_module("Contacts").get_contact(muc_jid)
        if isinstance(room, GroupchatContact):
            for participant in room.get_participants():
                if participant.real_jid is None:
                    continue
                if participant.affiliation in (
                    Affiliation.MEMBER,
                    Affiliation.ADMIN,
                    Affiliation.OWNER,
                ):
                    candidates.add(participant.real_jid)
        members = {
            str(jid.new_as_bare())
            for jid in candidates
            if jid.localpart and not self._client.is_own_jid(jid)
        }
        self._backend.set_group_members(str(muc_jid), members)
        if not self._is_pq_enabled():
            return
        for jid in members:
            self._request_device_list_ttl(jid)

    def _on_bundle_changed(
        self, _session: OMEMOPQSessionManager, _signal_name: str
    ) -> None:
        self._bundle_dirty = True
        self._schedule_flush()

    def _queue_key_transport_reply(self, jid: str, device_id: int) -> None:
        """Session completion / heartbeat, sent once the stream goes quiet.

        monocles postpones these during catch-up and completes each session
        once afterwards.
        """
        self._pending_key_transport_replies.add((jid, device_id))
        self._schedule_flush()

    def _schedule_flush(self) -> None:
        if self._flush_source is not None:
            GLib.source_remove(self._flush_source)
        self._flush_source = GLib.timeout_add_seconds(FLUSH_DELAY_SECONDS, self._flush)

    def _flush(self) -> bool:
        self._flush_source = None
        if not self._client.state.is_available:
            # Sent after the next sign-in (_on_signed_in).
            return GLib.SOURCE_REMOVE
        if self._bundle_dirty and self._bundle_publish_allowed:
            self._bundle_dirty = False
            self._republish_bundle()
        pending = self._pending_key_transport_replies
        self._pending_key_transport_replies = set()
        for jid, device_id in pending:
            self._send_key_transport_message(jid, device_id)
        return GLib.SOURCE_REMOVE

    @property
    def backend(self) -> OMEMOPQSessionManager:
        return self._backend

    def get_our_public_key(self) -> OMEMOPQPublicKeyData | None:
        device_id, ik = self._backend.get_our_identity()
        return OMEMOPQPublicKeyData(
            active=True,
            address=self._client.jid,
            label=None,
            last_seen=None,
            fingerprint=self._backend.get_our_fingerprint(),
            trust=Trust.VERIFIED,
            device_id=device_id,
            public_key=ik,
            hybrid_fingerprint=self._backend.get_our_hybrid_fingerprint(),
        )

    def get_public_keys(self, jid: JID, *, is_groupchat: bool) -> list[PublicKeyData]:
        infos = self._backend.get_identity_infos(
            str(jid),
            only_active=is_groupchat,
            trust=OMEMOTrust.UNDECIDED if is_groupchat else None,
        )
        result: list[PublicKeyData] = []
        for info in infos:
            last_seen = None
            if info.last_seen is not None:
                last_seen = dt.datetime.fromtimestamp(info.last_seen, dt.UTC)
            result.append(
                OMEMOPQPublicKeyData(
                    active=info.active,
                    address=JID.from_string(info.address),
                    label=info.label,
                    last_seen=last_seen,
                    fingerprint=info.classical_fingerprint,
                    trust=Trust[info.trust.name],
                    device_id=info.device_id,
                    public_key=info.public_key,
                    hybrid_fingerprint=info.hybrid_fingerprint,
                )
            )
        return result

    def set_public_key_trust(
        self, public_key_data: PublicKeyData, trust: Trust
    ) -> None:
        data = cast(OMEMOPQPublicKeyData, public_key_data)
        self._backend.set_trust(
            str(data.address), data.public_key, OMEMOTrust[trust.name]
        )

    def remove_public_key(self, public_key_data: PublicKeyData) -> None:
        data = cast(OMEMOPQPublicKeyData, public_key_data)
        self._backend.delete_session(
            str(data.address), data.device_id, delete_identity=True
        )

    def check_send_preconditions(self, contact: types.ChatContactT) -> bool:
        if not self._is_pq_enabled():
            app.ged.raise_event(
                EncryptionInfo(
                    account=contact.account,
                    jid=contact.jid,
                    type=EncryptionInfoMsg.PQ_DISABLED,
                    message=EncryptionInfoMsg.PQ_DISABLED.value,
                )
            )
            return False
        if isinstance(contact, GroupchatContact):
            jid = str(contact.jid)
            if not self._groupchat_pre_conditions_satisfied(contact):
                return False
        else:
            recipient, _sce_to = self._get_encryption_addresses(contact.jid)
            if recipient is None:
                app.ged.raise_event(
                    EncryptionInfo(
                        account=contact.account,
                        jid=contact.jid,
                        type=EncryptionInfoMsg.PQ_PM_NO_REAL_JID,
                        message=EncryptionInfoMsg.PQ_PM_NO_REAL_JID.value,
                    )
                )
                return False
            jid = recipient
            if not self._chat_pre_conditions_satisfied(contact, jid):
                return False
        if self.backend.get_identity_infos(
            jid, only_active=True, trust=OMEMOTrust.UNDECIDED
        ):
            app.ged.raise_event(
                EncryptionInfo(
                    account=contact.account,
                    jid=contact.jid,
                    type=EncryptionInfoMsg.UNDECIDED_FINGERPRINTS,
                    message=EncryptionInfoMsg.UNDECIDED_FINGERPRINTS.value,
                )
            )
            return False
        return True

    def _groupchat_pre_conditions_satisfied(
        self, contact: types.GroupchatContactT
    ) -> bool:
        if not self._is_omemo_groupchat(contact.jid):
            app.ged.raise_event(
                EncryptionInfo(
                    account=contact.account,
                    jid=contact.jid,
                    type=EncryptionInfoMsg.BAD_MUC_CONFIG,
                    message=EncryptionInfoMsg.BAD_MUC_CONFIG.value.format(
                        encryption=PQ_PROTOCOL
                    ),
                )
            )
            return False
        jid = str(contact.jid)
        has_trusted = False
        for member_jid in self.backend.get_group_members(jid, without_self=False):
            if self.backend.get_devices(member_jid, without_self=True):
                self._request_bundles_for_new_devices(member_jid)
            else:
                self._request_device_list_ttl(member_jid)
            if self._has_trusted_keys(member_jid):
                has_trusted = True
        if not has_trusted:
            app.ged.raise_event(
                EncryptionInfo(
                    account=contact.account,
                    jid=contact.jid,
                    type=EncryptionInfoMsg.NO_FINGERPRINTS,
                    message=EncryptionInfoMsg.NO_FINGERPRINTS.value,
                )
            )
            return False
        return True

    def _chat_pre_conditions_satisfied(
        self, contact: types.ChatContactT, jid: str
    ) -> bool:
        if not self.backend.get_devices(jid, without_self=True):
            self._request_devicelist(jid)
            app.ged.raise_event(
                EncryptionInfo(
                    account=contact.account,
                    jid=contact.jid,
                    type=EncryptionInfoMsg.QUERY_DEVICES,
                    message=EncryptionInfoMsg.QUERY_DEVICES.value,
                )
            )
            return False
        self._request_bundles_for_new_devices(jid)
        if not self._has_trusted_keys(jid):
            app.ged.raise_event(
                EncryptionInfo(
                    account=contact.account,
                    jid=contact.jid,
                    type=EncryptionInfoMsg.NO_FINGERPRINTS,
                    message=EncryptionInfoMsg.NO_FINGERPRINTS.value,
                )
            )
            return False
        return True

    def _is_omemo_groupchat(self, room_jid: JID) -> bool:
        return str(room_jid) in self._omemo_groupchats

    @staticmethod
    def _get_sce_metadata(stanza: Message) -> str:
        parts: list[str] = []
        for tag, namespace in SCE_INNER_TAGS:
            parts.extend(str(node) for node in stanza.getTags(tag, namespace=namespace))
        return "".join(parts)

    def encrypt_message(self, message: OutgoingMessage) -> bool:
        if not self._is_pq_enabled():
            return False

        stanza = message.get_stanza()
        body = message.get_text() or stanza.getBody() or ""
        metadata = self._get_sce_metadata(stanza)
        if not body and not metadata:
            return False

        remote_jid = message.contact.jid
        recipient, sce_to = self._get_encryption_addresses(remote_jid)
        if recipient is None:
            self._log.warning("No real JID for PQ private message to %s", remote_jid)
            return False

        is_content = message.has_text() or message.retraction_id is not None
        omemo_message = self.backend.encrypt(
            recipient,
            body,
            groupchat=message.is_groupchat,
            extra_content=metadata,
            sce_to=sce_to,
        )
        if omemo_message is None:
            self._log.warning("PQ encryption returned no message for %s", recipient)
            if is_content:
                app.ged.raise_event(
                    EncryptionInfo(
                        account=self._account,
                        jid=remote_jid,
                        type=EncryptionInfoMsg.NO_FINGERPRINTS,
                        message=EncryptionInfoMsg.NO_FINGERPRINTS.value,
                    )
                )
                raise Exception("PQ encryption error")
            return False

        assert omemo_message.payload is not None
        has_no_store = stanza.getTag("no-store", namespace=Namespace.HINTS) is not None
        create_omemo_pq_message(
            stanza,
            _lib_to_wire_message(omemo_message),
            store_hint=not has_no_store,
            fallback_body=is_content,
            node_whitelist=OUTER_NODE_WHITELIST,
        )
        message.set_encryption(
            EncryptionData(
                protocol=PQ_PROTOCOL,
                key="Unknown",
                trust=Trust[OMEMOTrust.VERIFIED.name],
            )
        )
        return True

    def _get_encryption_addresses(self, jid: JID) -> tuple[str | None, str | None]:
        """(JID whose devices are keyed, SCE <to> if different).

        A MUC private message is keyed to the occupant's real JID and bound
        to the room bare JID, like monocles (encryptOmemo2: MODE_MULTI).
        """
        if (
            jid.resource is None
            or self._client.get_module("MUC").get_muc_data(jid.new_as_bare()) is None
        ):
            return jid.bare, None
        contact = self._client.get_module("Contacts").get_contact_if_exists(jid)
        if not isinstance(contact, GroupchatParticipant) or contact.real_jid is None:
            return None, jid.bare
        return contact.real_jid.bare, jid.bare

    def _send_key_transport_message(self, jid: str, device_id: int) -> None:
        """Heal / heartbeat / session completion (proto §4.10)."""
        if not self._is_pq_enabled():
            return
        omemo_message = self.backend.encrypt_key_transport(jid, [device_id])
        if omemo_message is None:
            self._log.warning("PQ key transport to %s:%s failed", jid, device_id)
            return
        self._log.info("Send PQ key transport to %s:%s", jid, device_id)
        stanza = get_key_transport_message(
            "chat", jid, _lib_to_wire_message(omemo_message)
        )
        self._client.send_stanza(stanza)

    def _reject_dual_stack(
        self,
        _client: types.NBXMPPClient,
        stanza: Message,
        properties: MessageProperties,
    ) -> None:
        """A stanza carrying PQ and legacy <encrypted> is a downgrade attempt.

        The server would decide which stack wins, so drop it entirely
        (monocles MessageParser).
        """
        if stanza.getTag("encrypted", namespace=Namespace.OMEMO_TEMP) is None:
            return
        self._log.warning(
            "Drop stanza from %s carrying both PQ and legacy OMEMO", properties.jid
        )
        raise NodeProcessed

    def _drop_plaintext_metadata(
        self,
        _client: types.NBXMPPClient,
        stanza: Message,
        properties: MessageProperties,
    ) -> None:
        # Only a parsed PQ payload is handled (and stripped) by _message_received;
        # a bare or malformed <encrypted/> must not shield plaintext metadata.
        if properties.omemo_pq is not None:
            return
        if properties.type.is_error:
            return
        remote_jid = properties.remote_jid
        if remote_jid is None:
            return
        contact = self._client.get_module("Contacts").get_contact_if_exists(remote_jid)
        if not isinstance(
            contact, BareContact | GroupchatContact | GroupchatParticipant
        ):
            return
        if contact.settings.get("encryption") != "OMEMOPQ":
            return
        removed = self._strip_tags(stanza, _UNAUTHENTICATED_METADATA)
        if removed:
            self._log.info(
                "Ignore %s unencrypted metadata element(s) from %s",
                removed,
                properties.jid,
            )

    def _message_received(
        self,
        _client: types.NBXMPPClient,
        stanza: Message,
        properties: MessageProperties,
    ) -> None:
        # An error can echo the outgoing encrypted payload. Leave it to Message.
        if properties.type.is_error:
            return

        # Own MUC echo of this device is not decryptable. ACK pending by
        # origin-id, then NodeProcessed so Message never inserts an EME row.
        if properties.from_muc and self._is_own_muc_message(properties):
            wire = properties.omemo_pq
            if wire is None or wire.sid == self.backend.get_our_device():
                self._ack_own_muc_reflection(properties)
                raise NodeProcessed

        # Metadata-only packets have no outer body; failed decrypt must not
        # spawn an EME / "not for this device" bubble.
        is_content_message = stanza.getBody() is not None

        # Nothing outside <encrypted> is believed, decryptable or not.
        self._strip_forgeable_outer_content(stanza)
        # The PQ container identifies the protocol even if the EME hint is
        # missing. A decryption failure must never display the outer body.
        delete_nodes(stanza, "encryption", Namespace.EME)
        if is_content_message:
            properties.eme = EMEData(name=PQ_PROTOCOL, namespace=Namespace.OMEMO_PQ)
        if properties.omemo_pq is None or not self._is_pq_enabled():
            # Malformed, or PQ off: left to the EME fallback.
            if not is_content_message:
                raise NodeProcessed
            return

        if properties.is_muc_pm:
            from_jid = self._process_muc_pm(properties)
        elif properties.carbon is not None and properties.carbon.is_sent:
            from_jid = self._own_jid_str
        elif properties.is_mam_message:
            from_jid = self._process_mam_message(properties)
        elif properties.from_muc:
            from_jid = self._process_muc_message(properties)
        else:
            assert properties.jid is not None
            from_jid = properties.jid.bare
        if from_jid is None:
            # Without a real JID there is no session to decrypt with.
            self._log.info("Drop PQ message from unknown MUC sender")
            raise NodeProcessed

        wire = properties.omemo_pq
        sce_to = self._sce_recipient(properties, from_jid)

        try:
            decrypted = self.backend.decrypt_message(
                _wire_to_lib_message(wire),
                from_jid,
                stanza_time=self._stanza_time(stanza, properties),
                sce_to=sce_to,
            )
        except PqIdentityChanged as error:
            # Never rebuild over a pin mismatch: that would accept the new key.
            self._log.warning(
                "PQ identity of %s:%s changed: %s", from_jid, wire.sid, error
            )
            self._notify_identity_changed(from_jid, wire.sid)
            raise NodeProcessed
        except KeyExchangeMessage as kex:
            if kex.reply_with_key_transport:
                self._queue_key_transport_reply(from_jid, wire.sid)
            raise NodeProcessed
        except (DuplicateMessage, SelfMessage):
            raise NodeProcessed
        except BrokenSession:
            if not properties.is_mam_message and self._can_heal_session(
                properties, from_jid
            ):
                self._heal_session(from_jid, wire.sid)
            if not is_content_message:
                raise NodeProcessed
            return
        except (DecryptionFailed, PqAuthFailed) as error:
            self._log.warning(
                "Could not decrypt PQ message from %s: %s", from_jid, error
            )
            if not is_content_message:
                raise NodeProcessed
            return
        except MessageNotForDevice:
            if wire.payload is None or not is_content_message:
                raise NodeProcessed
            # The placeholder has encryption metadata for display only.
            delete_nodes(stanza, "request", Namespace.RECEIPTS)
            properties.eme = None
            self._restore_decrypted_stanza(
                stanza,
                _(
                    "This message was encrypted with PQ OMEMO2, but not for your device."
                ),
                "",
            )
            properties.encrypted = EncryptionData(
                protocol=PQ_PROTOCOL,
                key="Unknown",
                trust=Trust.UNTRUSTED,
            )
            raise StanzaDecrypted

        if decrypted.reply_with_key_transport:
            self._queue_key_transport_reply(from_jid, wire.sid)
        properties.eme = None
        self._restore_decrypted_stanza(
            stanza,
            decrypted.body,
            decrypted.metadata_xml,
            groupchat=properties.from_muc,
        )
        properties.encrypted = EncryptionData(
            protocol=PQ_PROTOCOL,
            key=decrypted.fingerprint or "Unknown",
            trust=Trust[decrypted.trust.name],
        )
        # Rebuild handlers with priority > 9 so reinjected metadata is parsed.
        raise StanzaDecrypted

    def _stanza_time(
        self, stanza: Message, properties: MessageProperties
    ) -> float | None:
        """Server-asserted send time for the §4.6.2 SCE <time> window.

        Delays are parsed by nbxmpp only after this handler, so read them here.
        None means "now" (live delivery).
        """
        if properties.mam is not None:
            return properties.mam.timestamp
        own = self._client.get_bound_jid()
        trusted = [own.bare, own.domain]
        if properties.from_muc and properties.jid is not None:
            trusted += [properties.jid.bare, properties.jid.domain]
        stamp = parse_delay(stanza, from_=trusted)
        return cast(float | None, stamp)

    def _notify_identity_changed(self, jid: str, device_id: int) -> None:
        if (jid, device_id) in self._identity_change_notified:
            return
        self._identity_change_notified.add((jid, device_id))
        self._encryption_info(jid, EncryptionInfoMsg.PQ_IDENTITY_CHANGED, device_id)

    def _encryption_info(
        self, jid: str, msg: EncryptionInfoMsg, device_id: int
    ) -> None:
        app.ged.raise_event(
            EncryptionInfo(
                account=self._account,
                jid=JID.from_string(jid),
                type=msg,
                message=msg.value.format(device_id=device_id),
            )
        )

    def pq_uri_entries(
        self, jid: str, entries: list[dict[str, str | int]]
    ) -> list[dict[str, str | int]]:
        """Entries of a verification URI that concern PQ OMEMO2.

        ``omemo-sid-`` may carry a legacy OMEMO fingerprint (§10.1). Without a
        hybrid value it is only applied to a PQ identity we already know, so a
        legacy-only link never creates a VERIFIED row in the PQ store.
        """
        own = self._client.is_own_jid(jid)
        known = {
            info.classical_fingerprint for info in self.backend.get_identity_infos(jid)
        }
        return [
            entry
            for entry in entries
            if not (own and entry["device_id"] == self.backend.get_our_device())
            and ("hybrid_fingerprint" in entry or entry["fingerprint"] in known)
        ]

    def verify_uri_fingerprints(
        self, jid: str, entries: list[dict[str, str | int]]
    ) -> None:
        """Apply fingerprints from a confirmed xmpp: verification URI (§10.1).

        Desktop counterpart of monocles' QR scan. A hybrid value is the only
        input that may replace a pq-ik pin: a matching pin just marks the
        device verified, otherwise the device's bundle is fetched and a
        matching published identity is (re-)pinned. A classical-only value
        verifies that identity key and never touches the pin.
        """
        if not self._is_pq_enabled() or not self._client.state.is_available:
            return
        known = {info.device_id: info for info in self.backend.get_identity_infos(jid)}
        for entry in self.pq_uri_entries(jid, entries):
            device_id = int(entry["device_id"])
            classical = str(entry["fingerprint"])
            hybrid = entry.get("hybrid_fingerprint")
            if not isinstance(hybrid, str):
                self.backend.set_trust(
                    jid, b"\x05" + bytes.fromhex(classical), OMEMOTrust.VERIFIED
                )
                self._encryption_info(
                    jid, EncryptionInfoMsg.PQ_VERIFICATION_SUCCEEDED, device_id
                )
                continue
            info = known.get(device_id)
            if (
                info is not None
                and info.hybrid_fingerprint == hybrid
                and info.classical_fingerprint == classical
            ):
                self.backend.set_trust(jid, info.public_key, OMEMOTrust.VERIFIED)
                self._identity_change_notified.discard((jid, device_id))
                self._encryption_info(
                    jid, EncryptionInfoMsg.PQ_VERIFICATION_SUCCEEDED, device_id
                )
                continue
            self._encryption_info(
                jid, EncryptionInfoMsg.PQ_VERIFICATION_PENDING, device_id
            )
            self._verify_hybrid_from_bundle(jid, device_id, hybrid, classical)

    @as_task
    def _verify_hybrid_from_bundle(
        self, jid: str, device_id: int, hybrid: str, classical: str
    ) -> Generator[Any, Any]:
        _task = yield  # noqa: F841
        bundle = yield self._nbxmpp("OMEMOPQ").request_bundle(jid, device_id)
        if is_error(bundle) or bundle is None:
            self._encryption_info(
                jid, EncryptionInfoMsg.PQ_VERIFICATION_FAILED_FETCH, device_id
            )
            return
        lib_bundle = _wire_to_lib_bundle(cast(WireBundle, bundle))
        verified = False
        if (
            lib_bundle.device_id == device_id
            and classical_fingerprint(lib_bundle.ik) == classical
        ):
            try:
                verified = self.backend.verify_hybrid_fingerprint(
                    jid, lib_bundle, hybrid
                )
            except Exception as error:
                self._log.warning(
                    "PQ hybrid verification of %s:%s: %s", jid, device_id, error
                )
        if not verified:
            self._encryption_info(
                jid, EncryptionInfoMsg.PQ_VERIFICATION_FAILED_MISMATCH, device_id
            )
            return
        self._identity_change_notified.discard((jid, device_id))
        self._log.info("Verified hybrid fingerprint of %s:%s", jid, device_id)
        self._encryption_info(
            jid, EncryptionInfoMsg.PQ_VERIFICATION_SUCCEEDED, device_id
        )

    def _can_heal_session(self, properties: MessageProperties, jid: str) -> bool:
        # A failed decrypt does not authorize a reply that reveals our presence.
        remote_jid = properties.remote_jid
        if (
            (properties.from_muc or properties.is_muc_pm)
            and remote_jid is not None
            and self._is_omemo_groupchat(remote_jid.new_as_bare())
        ):
            return True
        if jid == self._own_jid_str:
            return True
        peer = JID.from_string(jid)
        if self._client.get_module("Roster").get_item(peer) is not None:
            return True
        return app.storage.archive.has_outgoing_message(self._account, peer)

    def _heal_session(self, jid: str, device_id: int) -> None:
        """Rebuild a broken session from the bundle and send an empty message.

        Live messages only: during MAM catch-up old ratchet steps are expected
        to fail and rebuilding would break a working session.
        """
        if (jid, device_id) in self._heal_attempts:
            return
        self._heal_attempts.add((jid, device_id))
        self._log.info("Heal PQ session with %s:%s", jid, device_id)
        self._request_bundle(jid, device_id, send_key_transport=True)

    def _sce_recipient(
        self, properties: MessageProperties, from_jid: str
    ) -> str | None:
        """Bare JID the sender bound into SCE <to>; None means our own bare."""
        if properties.remote_jid is None:
            return None
        if properties.from_muc or properties.is_muc_pm:
            return properties.remote_jid.bare
        # Our other devices' 1:1 messages (sent carbon or MAM) are addressed
        # to the counterpart, not to us.
        if from_jid == self._own_jid_str and not self._client.is_own_jid(
            properties.remote_jid
        ):
            return properties.remote_jid.bare
        return None

    @classmethod
    def _strip_forgeable_outer_content(cls, stanza: Message) -> None:
        cls._strip_tags(stanza, _FORGEABLE_OUTER_TAGS)

    @staticmethod
    def _strip_tags(stanza: Message, tags: list[tuple[str | None, str | None]]) -> int:
        removed = 0
        for tag, ns in tags:
            if tag is None:
                nodes = [c for c in stanza.getChildren() if c.getNamespace() == ns]
            elif ns is None:
                nodes = stanza.getTags(tag)
            else:
                nodes = stanza.getTags(tag, namespace=ns)
            for node in nodes:
                stanza.delChild(node)
                removed += 1
        return removed

    def _restore_decrypted_stanza(
        self,
        stanza: Message,
        plaintext: str,
        metadata_xml: str,
        *,
        groupchat: bool = False,
    ) -> None:
        delete_nodes(stanza, "encrypted", Namespace.OMEMO_PQ)
        delete_nodes(stanza, "body")
        if plaintext:
            stanza.setBody(plaintext)
        if not metadata_xml:
            return
        try:
            wrapper = Node(node=f"<root>{metadata_xml}</root>")
        except Exception:
            self._log.warning("Failed to reinject SCE metadata")
            return
        for child in list(wrapper.getChildren()):
            if (child.getName(), child.getNamespace()) not in _REINJECT_TAGS:
                continue
            # A groupchat <subject> would be applied as the room topic.
            if groupchat and child.getName() == "subject":
                continue
            stanza.addChild(node=child)

    def _is_own_muc_message(self, properties: MessageProperties) -> bool:
        remote_jid = properties.remote_jid
        if remote_jid is None or properties.jid is None:
            return False
        muc_data = self._client.get_module("MUC").get_muc_data(remote_jid)
        if muc_data is None:
            return False
        if muc_data.occupant_id is not None and properties.occupant_id is not None:
            return muc_data.occupant_id == properties.occupant_id
        return muc_data.nick == properties.jid.resource

    def _ack_own_muc_reflection(self, properties: MessageProperties) -> None:
        # Match pending by origin-id / message @id (client id). stanza-id is
        # only the MUC archive id written onto the pending row.
        origin_id = properties.origin_id or properties.id
        remote_jid = properties.remote_jid
        if origin_id is None or remote_jid is None:
            return
        stanza_id = self._client.get_module("Message")._get_stanza_id(properties)
        pk = app.storage.archive.update_pending_message(
            self._account, remote_jid, origin_id, stanza_id
        )
        if pk is None:
            return
        app.ged.raise_event(
            MessageAcknowledged(
                account=self._account,
                jid=remote_jid,
                pk=pk,
                stanza_id=stanza_id,
            )
        )

    def _process_muc_message(self, properties: MessageProperties) -> str | None:
        if properties.jid is None or properties.jid.is_bare:
            return None
        contact = self._client.get_module("Contacts").get_contact(
            properties.jid, groupchat=True
        )
        if not isinstance(contact, GroupchatParticipant):
            return None
        return self._checked_muc_sender(properties, contact.real_jid)

    def _process_muc_pm(self, properties: MessageProperties) -> str | None:
        """Sender of a MUC private message: our account, or the occupant's
        real JID from the live room (monocles getTrueCounterpart). The
        ``<item jid>`` of a PM in our own archive was written by the sender,
        so it is not believed.
        """
        if properties.carbon is not None and properties.carbon.is_sent:
            return self._own_jid_str
        if properties.from_ is not None and self._client.is_own_jid(properties.from_):
            return self._own_jid_str
        real_jid = self._real_jid_by_occupant_id(properties)
        if real_jid is None and properties.jid is not None and properties.jid.resource:
            contact = self._client.get_module("Contacts").get_contact_if_exists(
                properties.jid
            )
            if isinstance(contact, GroupchatParticipant):
                real_jid = contact.real_jid
        return self._checked_muc_sender(properties, real_jid)

    def _process_mam_message(self, properties: MessageProperties) -> str | None:
        assert properties.mam is not None
        assert properties.from_ is not None
        if not properties.from_muc:
            return properties.from_.bare
        real_jid = None
        if properties.muc_user is not None:
            real_jid = properties.muc_user.jid
        if real_jid is None:
            real_jid = self._real_jid_by_occupant_id(properties)
        return self._checked_muc_sender(properties, real_jid)

    def _real_jid_by_occupant_id(self, properties: MessageProperties) -> JID | None:
        if properties.occupant_id is None or properties.remote_jid is None:
            return None
        room = self._client.get_module("Contacts").get_contact(
            properties.remote_jid.new_as_bare(), groupchat=True
        )
        if not isinstance(room, GroupchatContact):
            return None
        for participant in room.get_participants():
            if participant.occupant_id == properties.occupant_id:
                return participant.real_jid
        return None

    def _checked_muc_sender(
        self, properties: MessageProperties, real_jid: JID | None
    ) -> str | None:
        if real_jid is None:
            return None
        if self._client.is_own_jid(real_jid) and properties.remote_jid is not None:
            # Our account has one occupant-id in a room; another one claiming
            # our JID would be decrypted as our own device's message.
            muc_data = self._client.get_module("MUC").get_muc_data(
                properties.remote_jid.new_as_bare()
            )
            own_occupant_id = muc_data.occupant_id if muc_data else None
            if (
                own_occupant_id is not None
                and properties.occupant_id is not None
                and own_occupant_id != properties.occupant_id
            ):
                self._log.warning(
                    "Drop PQ message claiming our JID from occupant %s",
                    properties.occupant_id,
                )
                return None
        return real_jid.bare

    def _check_if_omemo_capable(self, jid: JID) -> None:
        disco_info = app.storage.cache.get_last_disco_info(jid)
        assert disco_info is not None
        if disco_info.muc_is_members_only and disco_info.muc_is_nonanonymous:
            self._omemo_groupchats.add(str(jid))
        else:
            self._omemo_groupchats.discard(str(jid))

    def _request_bundles_for_new_devices(self, jid: str) -> None:
        for address in dict.fromkeys((jid, self._own_jid_str)):
            for device_id in self.backend.get_devices_without_sessions(address):
                self._request_bundle_ttl(address, device_id)

    def _has_trusted_keys(self, jid: str) -> bool:
        infos = self.backend.get_identity_infos(
            jid, only_active=True, trust=[OMEMOTrust.VERIFIED, OMEMOTrust.BLIND]
        )
        return bool(infos)

    @as_task
    def _publish_bundle_if_changed(self) -> Generator[Any, Any]:
        """Republish on sign-in only when the server copy differs, and never
        over another device's bundle that happens to use our device id.
        """
        _task = yield  # noqa: F841
        device_id = self.backend.get_our_device()
        remote = yield self._nbxmpp("OMEMOPQ").request_bundle(
            self._own_jid_str, device_id
        )
        if is_error(remote):
            if getattr(remote, "condition", None) != "item-not-found":
                self._log.warning("Could not check our PQ bundle: %s", remote)
                return
            remote = None
        local = self.backend.get_bundle()
        if remote is not None:
            remote = _wire_to_lib_bundle(cast(WireBundle, remote))
            if remote.ik != local.ik or remote.pq_ik != local.pq_ik:
                self._log.error(
                    "PQ device id %s is published with another identity; "
                    "not overwriting it",
                    local.device_id,
                )
                return
        if remote is not None and _bundle_key(remote) == _bundle_key(local):
            self._log.info("PQ bundle on server is current")
        else:
            if not self._is_pq_enabled():
                return
            self._log.info("Publish PQ bundle after sign in")
            result = yield self._publish_bundle(local)
            if is_error(result):
                self._log.warning("Could not publish our PQ bundle: %s", result)
                return
        self._bundle_publish_allowed = True

    def _republish_bundle(self) -> None:
        if not self._bundle_publish_allowed or not self._is_pq_enabled():
            return
        self._publish_bundle(
            self.backend.get_bundle(), callback=self._on_bundle_published
        )

    def _publish_bundle(
        self, bundle: OMEMOPQBundle, callback: Callable[[Task], None] | None = None
    ) -> Task:
        return self._nbxmpp("OMEMOPQ").set_bundle(
            _lib_to_wire_bundle(bundle), callback=callback
        )

    def _on_bundle_published(self, task: Task) -> None:
        result = task.get_result()
        if not task.state.is_cancelled and isinstance(result, Exception):
            self._log.warning("Could not republish our PQ bundle: %s", result)

    @cache_with_ttl(ttl=7200)
    def _request_bundle_ttl(self, jid: str, device_id: int) -> None:
        self._request_bundle(jid, device_id)

    @as_task
    def _request_bundle(
        self, jid: str, device_id: int, *, send_key_transport: bool = False
    ) -> Generator[Any, Any]:
        """Fetch a bundle and build a session.

        Like monocles, a plain fetch sends nothing: the first real message
        carries the kex. Session healing sends a key transport message immediately.
        """
        _task = yield  # noqa: F841
        if not self._is_pq_enabled():
            return
        session = self._storage.load_session(jid, device_id)
        listed = device_id in self.backend.get_devices(jid)
        bundle = yield self._nbxmpp("OMEMOPQ").request_bundle(jid, device_id)
        if is_error(bundle) or bundle is None:
            self._log.warning(
                "PQ bundle request failed for %s:%s: %s", jid, device_id, bundle
            )
            return
        if not self._is_pq_enabled():
            return
        if listed and device_id not in self.backend.get_devices(jid):
            self._log.info("Ignore PQ bundle for removed device %s:%s", jid, device_id)
            return
        if session != self._storage.load_session(jid, device_id):
            self._log.info(
                "Ignore PQ bundle after session changed for %s:%s", jid, device_id
            )
            return
        try:
            self.backend.build_session(
                jid, _wire_to_lib_bundle(cast(WireBundle, bundle))
            )
        except PqIdentityChanged as error:
            self._log.warning("PQ session build refused: %s", error)
            self._notify_identity_changed(jid, device_id)
            return
        except Exception as error:
            self._log.error("PQ session build failed: %s", error)
            return
        if send_key_transport:
            self._send_key_transport_message(jid, device_id)
        app.ged.raise_event(
            EncryptionInfo(
                account=self._account,
                jid=JID.from_string(jid),
                type=EncryptionInfoMsg.SESSION_BUILD,
                message=EncryptionInfoMsg.SESSION_BUILD.value.format(
                    device_id=device_id
                ),
            )
        )

    def _set_devicelist(self, devicelist: list[int] | None = None) -> None:
        own = self.backend.get_our_device()
        others = [d for d in dict.fromkeys(devicelist or []) if d != own]
        self._nbxmpp("OMEMOPQ").set_devicelist([own, *others])

    @cache_with_ttl(ttl=7200)
    def _request_device_list_ttl(self, jid: str) -> None:
        self._request_devicelist(jid)

    @as_task
    def _request_devicelist(self, jid: str | None = None) -> Generator[Any, Any]:
        _task = yield  # noqa: F841
        if jid is None:
            jid = self._own_jid_str
        devicelist = yield self._nbxmpp("OMEMOPQ").request_devicelist(jid=jid)
        if is_error(devicelist):
            # Only a missing node means "no devices". A transient error must
            # not deactivate devices or republish our own list without them.
            if getattr(devicelist, "condition", None) != "item-not-found":
                self._log.warning(
                    "PQ devicelist request for %s failed: %s", jid, devicelist
                )
                return
            devicelist = []
        self._process_devicelist_update(jid, cast(list[int], devicelist or []))

    @event_node(Namespace.OMEMO_PQ_DEVICES)
    def _devicelist_notification_received(
        self,
        _client: types.NBXMPPClient,
        _stanza: Message,
        properties: MessageProperties,
    ) -> None:
        assert properties.pubsub_event is not None
        event = properties.pubsub_event
        if event.retracted:
            return
        # A payload-less notification says nothing; only delete/purge empties.
        if event.data is None and not (event.deleted or event.purged):
            return
        devicelist = cast(list[int], event.data or [])
        self._process_devicelist_update(str(properties.jid), devicelist)

    def _process_devicelist_update(self, jid: str, devicelist: list[int]) -> None:
        if not self._is_pq_enabled():
            # Would re-add our device to the list and fetch bundles.
            return
        own_devices = self._client.jid.bare_match(jid)
        if own_devices:
            jid = self._own_jid_str
        self.backend.update_devicelist(jid, devicelist)
        self._request_bundles_for_new_devices(jid)
        if (
            own_devices
            and self._bundle_publish_allowed
            and self.backend.get_our_device() not in devicelist
        ):
            if len(devicelist) >= MAX_DEVICES:
                self._log.warning(
                    "Own PQ device list reached the limit; skipping publish"
                )
                return
            self._set_devicelist(devicelist)

    def clear_keylist(self) -> None:
        self.backend.update_devicelist(
            self._own_jid_str, [self.backend.get_our_device()]
        )
        self._set_devicelist()

    def _legacy_trust_uri_params(self, jid: JID) -> list[tuple[str, str]]:
        iri = parse_uri(self._client.get_module("OMEMO").compose_trust_uri(jid))
        if not isinstance(iri, XmppIri):
            return []
        return [(k, v) for k, v in iri.params.items() if k.startswith("omemo-sid-")]

    def compose_trust_uri(self, jid: JID) -> str:
        identities: list[tuple[int, str, str | None]] = []
        for info in self._backend.get_identity_infos(
            jid.bare, only_active=True, trust=OMEMOTrust.VERIFIED
        ):
            identities.append(
                (info.device_id, info.classical_fingerprint, info.hybrid_fingerprint)
            )
        if self._client.is_own_jid(jid):
            device_id, _ik = self._backend.get_our_identity()
            identities.insert(
                0,
                (
                    device_id,
                    self._backend.get_our_fingerprint(),
                    self._backend.get_our_hybrid_fingerprint(),
                ),
            )
        params = [
            *self._legacy_trust_uri_params(jid),
            *build_omemo_pq_uri_params(identities, legacy_active=True),
        ]
        query = (XmppUriQuery.MESSAGE.value, params) if params else None
        return jid.new_as_bare().to_iri(query)

    def cleanup(self) -> None:
        app.settings.disconnect_signals(self)
        if self._flush_source is not None:
            GLib.source_remove(self._flush_source)
            self._flush_source = None
        BaseModule.cleanup(self)
        self.backend.destroy()
        del self._backend
