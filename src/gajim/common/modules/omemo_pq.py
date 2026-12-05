# SPDX-FileCopyrightText: Contributors to ResonChat
#
# SPDX-License-Identifier: GPL-3.0-only
"""PQ OMEMO2 module — parallel to modules.omemo, fully independent stack."""

from __future__ import annotations

from typing import Any
from typing import cast
from typing import Literal

import datetime as dt
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

from nbxmpp.errors import is_error
from nbxmpp.exceptions import StanzaDecrypted
from nbxmpp.modules.omemo_pq import create_omemo_pq_message
from nbxmpp.modules.omemo_pq import get_pq_key_transport_message
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.protocol import Node
from nbxmpp.protocol import NodeProcessed
from nbxmpp.structs import EncryptionData
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import OMEMOPQAuth
from nbxmpp.structs import OMEMOPQBundle as WireBundle
from nbxmpp.structs import OMEMOPQMessage as WireMessage
from nbxmpp.structs import StanzaHandler
from omemo_pq.const import OMEMOTrust
from omemo_pq.exceptions import DecryptionFailed
from omemo_pq.exceptions import DuplicateMessage
from omemo_pq.exceptions import KeyExchangeMessage
from omemo_pq.exceptions import MessageNotForDevice
from omemo_pq.exceptions import PqAuthFailed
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
from gajim.common.const import Trust as GajimTrust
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

# Outer stanza whitelist after SCE encrypt (hints + origin-id; EME added separately).
OUTER_ALLOWED_TAGS = [
    ("no-store", Namespace.HINTS),
    ("store", Namespace.HINTS),
    ("no-copy", Namespace.HINTS),
    ("no-permanent-store", Namespace.HINTS),
    ("origin-id", Namespace.SID),
]

# Scooped into SCE <content>; hints / origin-id / EME stay outer.
SCE_METADATA_TAGS = [
    ("request", Namespace.RECEIPTS),
    ("received", Namespace.RECEIPTS),
    ("active", Namespace.CHATSTATES),
    ("gone", Namespace.CHATSTATES),
    ("inactive", Namespace.CHATSTATES),
    ("paused", Namespace.CHATSTATES),
    ("composing", Namespace.CHATSTATES),
    ("markable", Namespace.CHATMARKERS),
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
    ("subject", None),
    ("thread", None),
    ("Description", Namespace.RDF),
]

# Strip forged outer copies before reinjecting authenticated SCE metadata.
_STRIP_BEFORE_REINJECT = [
    (None, Namespace.CHATSTATES),
    ("received", Namespace.RECEIPTS),
    ("received", Namespace.CHATMARKERS),
    ("displayed", Namespace.CHATMARKERS),
    ("acknowledged", Namespace.CHATMARKERS),
]

@dataclass
class OMEMOPQPublicKeyData(PublicKeyData):
    device_id: int
    public_key: bytes
    pq_public_key: bytes | None
    hybrid_fingerprint: str | None

    def pretty_fingerprint(self, wrap: bool = True) -> str:
        fp = self.hybrid_fingerprint or self.fingerprint
        return format_fingerprint(fp, "PQ-OMEMO2", wrap=wrap)

def _to_lib_bundle(wire: WireBundle) -> OMEMOPQBundle:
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
        kem_spk_signature=wire.kem_spk_signature,
        kem_otpks=[pk(p) for p in wire.kem_otpks],  # type: ignore[arg-type]
        pq_ik=wire.pq_ik,
        pq_sig=wire.pq_sig,
        ik_sig=wire.ik_sig,
        namespace=wire.namespace,
        rev=wire.rev,
    )

def _to_wire_message(msg: OMEMOPQMessage) -> WireMessage:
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
        flat_keys=msg.flat_keys,
        payload=msg.payload,
        commit=msg.commit,
        pq_auth=pq_auth,
    )

def _from_wire_message(wire: WireMessage) -> OMEMOPQMessage:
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
        flat_keys=dict(wire.flat_keys),
        payload=wire.payload,
        commit=wire.commit,
        pq_auth=pq_auth,
    )

class OMEMOPQ(BaseModule, CryptoModule):
    _nbxmpp_extends = "OMEMOPQ"
    _nbxmpp_methods = [
        "set_devicelist",
        "request_devicelist",
        "set_bundle",
        "request_bundle",
    ]

    def __init__(self, client: types.Client) -> None:
        BaseModule.__init__(self, client)
        self.handlers = [
            StanzaHandler(
                name="message",
                callback=self._message_received,
                ns=Namespace.OMEMO_PQ,
                priority=9,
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
        storage = OMEMOPQStorage(self._account, db_path, self._log)
        config = OMEMOPQConfig()
        self._backend = OMEMOPQSessionManager(
            self._own_jid_str, storage, config, self._account
        )
        self._backend.register_signal("republish-bundle", self._on_republish_bundle)
        self._omemo_groupchats: set[str] = set()

    @event_filter(["account"])
    def _on_signed_in(self, _event: SignedIn) -> None:
        if not self._is_pq_enabled():
            return
        self._log.info("Publish PQ bundle after sign in")
        purged = self._backend._storage.purge_non_mlkem1024_keys()
        if purged:
            self._log.info("Purged %s non-ML-KEM-1024 KEM keys", purged)
        self._backend._storage.prune_last_resort_by_missing_keys()
        self.set_bundle()
        self.request_devicelist()
        self._check_device_id_collision()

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
        affiliations = self._client.get_module("MUC").get_affiliations(muc_jid)
        members: set[JID] = set()
        members.update(*affiliations.values())
        self._backend.set_group_members(str(muc_jid), set(map(str, members)))
        for jid in map(str, members):
            self._request_device_list_ttl(jid)

    def _on_republish_bundle(
        self, _session: OMEMOPQSessionManager, _signal_name: str, bundle: OMEMOPQBundle
    ) -> None:
        self.set_bundle(bundle=bundle)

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
            pq_public_key=self._backend._storage.get_pq_public(),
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
                    trust=GajimTrust[info.trust.name],
                    device_id=info.device_id,
                    public_key=info.public_key,
                    pq_public_key=info.pq_public_key,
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
        jid = str(contact.jid)
        if isinstance(contact, GroupchatContact):
            if not self._groupchat_pre_conditions_satisfied(contact):
                return False
        else:
            if not self._chat_pre_conditions_satisfied(contact):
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
                        encryption="PQ-OMEMO2"
                    ),
                )
            )
            return False
        jid = str(contact.jid)
        has_trusted = False
        for member_jid in self.backend.get_group_members(jid, without_self=False):
            self._request_bundles_for_new_devices(member_jid)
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

    def _chat_pre_conditions_satisfied(self, contact: types.ChatContactT) -> bool:
        jid = str(contact.jid)
        if not self.backend.get_devices(jid, without_self=True):
            self.request_devicelist(jid)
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

    def _scoop_sce_metadata(self, stanza: Message) -> str:
        """Move conversation metadata into SCE content; strip from outer stanza."""
        parts: list[str] = []
        for tag, ns in SCE_METADATA_TAGS:
            node = stanza.getTag(tag, namespace=ns) if ns else stanza.getTag(tag)
            if node is None:
                continue
            parts.append(str(node))
            try:
                stanza.delChild(node)
            except Exception:
                pass
        return "".join(parts)

    @staticmethod
    def _is_content_message(message: OutgoingMessage) -> bool:
        """Content messages get an outer EME fallback body; metadata-only do not."""
        return bool(message.has_text() or message.retraction_id is not None)

    @staticmethod
    def _needs_pq_encryption(message: OutgoingMessage) -> bool:
        """True for text and SCE metadata (reaction/chatstate/marker/retract)."""
        return bool(
            message.has_text()
            or message.reaction_data is not None
            or message.chatstate
            or message.marker is not None
            or message.retraction_id is not None
        )

    def _encrypt_into_stanza(
        self,
        stanza: Message,
        *,
        remote_bare: str,
        body: str,
        extra: str,
        groupchat: bool,
        fallback_body: bool,
        raise_on_failure: bool = False,
        failure_jid: JID | None = None,
    ) -> bool:
        """Encrypt body+extra into SCE and attach PQ wire to ``stanza``."""
        if not body and not extra:
            return False

        omemo_message = self.backend.encrypt(
            remote_bare,
            body,
            groupchat=groupchat,
            extra_content=extra,
        )
        if omemo_message is None:
            self._log.warning("PQ encryption returned no message for %s", remote_bare)
            if raise_on_failure and failure_jid is not None:
                app.ged.raise_event(
                    EncryptionInfo(
                        account=self._account,
                        jid=failure_jid,
                        type=EncryptionInfoMsg.NO_FINGERPRINTS,
                        message=EncryptionInfoMsg.NO_FINGERPRINTS.value,
                    )
                )
                raise Exception("PQ Encryption error")
            return False

        assert omemo_message.payload is not None
        has_no_store = (
            stanza.getTag("no-store", namespace=Namespace.HINTS) is not None
        )
        create_omemo_pq_message(
            stanza,
            _to_wire_message(omemo_message),
            self._own_jid_str,
            store_hint=not has_no_store,
            fallback_body=fallback_body,
            node_whitelist=OUTER_ALLOWED_TAGS,  # type: ignore[arg-type]
        )
        return True

    def encrypt_message(self, message: OutgoingMessage) -> bool:
        if not self._needs_pq_encryption(message):
            return False

        remote_jid = message.contact.jid
        stanza = message.get_stanza()
        # Scoop metadata first; retract fallback body may remain on the stanza.
        extra = self._scoop_sce_metadata(stanza)
        body = message.get_text() or stanza.getBody() or ""
        if stanza.getBody() is not None:
            delete_nodes(stanza, "body")

        if not self._encrypt_into_stanza(
            stanza,
            remote_bare=remote_jid.bare,
            body=body,
            extra=extra,
            groupchat=message.is_groupchat,
            fallback_body=self._is_content_message(message),
            raise_on_failure=True,
            failure_jid=remote_jid,
        ):
            self._log.warning(
                "PQ encrypt skipped for %s: empty SCE content", remote_jid
            )
            return False

        # Pending MUC ACK matches origin-id / @id, not archive stanza-id.
        stanza.setID(message.message_id)
        stanza.setOriginID(message.message_id)
        message.set_encryption(
            EncryptionData(
                protocol="PQ-OMEMO2",
                key="Unknown",
                trust=GajimTrust[OMEMOTrust.VERIFIED.name],
            )
        )
        return True

    def encrypt_outgoing_stanza(
        self, stanza: Message, remote_jid: JID, *, groupchat: bool = False
    ) -> bool:
        """Encrypt a raw outgoing stanza (e.g. delivery receipts) under PQ."""
        extra = self._scoop_sce_metadata(stanza)
        body = stanza.getBody() or ""
        if stanza.getBody() is not None:
            delete_nodes(stanza, "body")
        return self._encrypt_into_stanza(
            stanza,
            remote_bare=remote_jid.bare,
            body=body,
            extra=extra,
            groupchat=groupchat,
            fallback_body=bool(body),
        )

    def _send_key_transport_message(
        self, typ: Literal["chat", "groupchat"], jid: str, devices: list[int]
    ) -> None:
        omemo_message = self.backend.encrypt_key_transport(
            jid, devices, empty_sce=True
        )
        if omemo_message is None:
            self._log.warning("PQ key transport to %s failed", jid)
            return
        transport = get_pq_key_transport_message(
            typ, jid, _to_wire_message(omemo_message), self._own_jid_str
        )
        self._client.send_stanza(transport)

    def _message_received(
        self,
        _client: types.NBXMPPClient,
        stanza: Message,
        properties: MessageProperties,
    ) -> None:
        # Own MUC echo of this device is not decryptable. ACK pending by
        # origin-id, then NodeProcessed so Message never inserts an EME row.
        if properties.from_muc and self._is_own_muc_message(properties):
            wire = properties.omemo_pq
            if wire is None or wire.sid == self.backend.get_our_device():
                self._ack_own_muc_reflection(properties)
                raise NodeProcessed

        if properties.omemo_pq is None:
            return

        if properties.carbon is not None and properties.carbon.is_sent:
            from_jid = self._own_jid_str
        elif properties.is_mam_message:
            from_jid = self._process_mam_message(properties)
        elif properties.from_muc:
            from_jid = self._process_muc_message(properties)
        else:
            assert properties.jid is not None
            from_jid = properties.jid.bare
        if from_jid is None:
            return

        wire = properties.omemo_pq
        # SCE/AEAD to: room bare (MUC), counterpart (sent carbon), else our bare.
        sce_to = None
        if properties.from_muc and properties.remote_jid is not None:
            sce_to = properties.remote_jid.bare
        elif (
            properties.carbon is not None
            and properties.carbon.is_sent
            and properties.remote_jid is not None
        ):
            sce_to = properties.remote_jid.bare

        # Metadata-only packets have no outer body; failed decrypt must not
        # spawn an EME / "not for this device" bubble.
        is_content_message = stanza.getBody() is not None
        try:
            plaintext, fingerprint, trust = self.backend.decrypt_message(
                _from_wire_message(wire), from_jid, sce_to=sce_to
            )
        except PqAuthFailed as error:
            self._log.warning("PQ auth failed from %s: %s", from_jid, error)
            self.request_devicelist(from_jid)
            self.request_bundle(from_jid, wire.sid)
            raise NodeProcessed
        except (KeyExchangeMessage, DuplicateMessage):
            raise NodeProcessed
        except SelfMessage:
            raise NodeProcessed
        except DecryptionFailed:
            if not is_content_message:
                raise NodeProcessed
            return
        except MessageNotForDevice:
            if wire.payload is None or not is_content_message:
                raise NodeProcessed
            plaintext = _(
                "This message was encrypted with PQ OMEMO2, but not for your device."
            )
            trust = OMEMOTrust.UNTRUSTED
            fingerprint = None

        self._prepare_pq_stanza(stanza, plaintext)
        properties.encrypted = EncryptionData(
            protocol="PQ-OMEMO2",
            key=fingerprint or "Unknown",
            trust=GajimTrust[trust.name],
        )
        # Rebuild handlers with priority > 9 so reinjected metadata is parsed.
        raise StanzaDecrypted

    def _strip_forged_outer_metadata(self, stanza: Message) -> None:
        for tag, ns in _STRIP_BEFORE_REINJECT:
            if tag is None:
                for child in list(stanza.getChildren()):
                    if child.getNamespace() == ns:
                        try:
                            stanza.delChild(child)
                        except Exception:
                            pass
                continue
            node = stanza.getTag(tag, namespace=ns)
            if node is not None:
                try:
                    stanza.delChild(node)
                except Exception:
                    pass

    def _prepare_pq_stanza(self, stanza: Message, plaintext: str) -> None:
        delete_nodes(stanza, "encrypted", Namespace.OMEMO_PQ)
        delete_nodes(stanza, "encryption", Namespace.EME)
        delete_nodes(stanza, "body")
        if plaintext:
            stanza.setBody(plaintext)
        self._strip_forged_outer_metadata(stanza)
        meta = self.backend.last_sce_metadata
        if meta:
            try:
                wrapper = Node(node=f"<root>{meta}</root>")
                for child in list(wrapper.getChildren()):
                    stanza.addChild(node=child)
            except Exception:
                self._log.warning("Failed to reinject SCE metadata")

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
        assert properties.jid is not None
        contact = self._client.get_module("Contacts").get_contact(properties.jid)
        assert isinstance(contact, GroupchatParticipant)
        if contact.real_jid is not None:
            return contact.real_jid.bare
        return None

    def _process_mam_message(self, properties: MessageProperties) -> str | None:
        assert properties.mam is not None
        assert properties.from_ is not None
        if properties.from_muc:
            if properties.muc_user is None or properties.muc_user.jid is None:
                return None
            return properties.muc_user.jid.bare
        return properties.from_.bare

    def _check_if_omemo_capable(self, jid: JID) -> None:
        disco_info = app.storage.cache.get_last_disco_info(jid)
        assert disco_info is not None
        if disco_info.muc_is_members_only and disco_info.muc_is_nonanonymous:
            self._omemo_groupchats.add(str(jid))
        else:
            self._omemo_groupchats.discard(str(jid))

    def _request_bundles_for_new_devices(self, jid_: str) -> None:
        for jid in [jid_, self._own_jid_str]:
            for device_id in self.backend.get_devices_without_sessions(jid):
                self._request_bundle_ttl(jid, device_id)

    def _has_trusted_keys(self, jid: str) -> bool:
        infos = self.backend.get_identity_infos(
            jid, only_active=True, trust=[OMEMOTrust.VERIFIED, OMEMOTrust.BLIND]
        )
        return bool(infos)

    def set_bundle(self, bundle: OMEMOPQBundle | None = None) -> None:
        if bundle is None:
            bundle = self.backend.get_bundle(Namespace.OMEMO_PQ)
        wire = WireBundle(
            device_id=bundle.device_id,
            ik=bundle.ik,
            spk=bundle.spk,  # type: ignore[arg-type]
            spk_signature=bundle.spk_signature,
            otpks=bundle.otpks,  # type: ignore[arg-type]
            kem_spk=bundle.kem_spk,  # type: ignore[arg-type]
            kem_spk_signature=bundle.kem_spk_signature,
            kem_otpks=bundle.kem_otpks,  # type: ignore[arg-type]
            pq_ik=bundle.pq_ik,
            pq_sig=bundle.pq_sig,
            ik_sig=bundle.ik_sig,
            namespace=bundle.namespace,
            rev=bundle.rev,
        )
        self._nbxmpp("OMEMOPQ").set_bundle(wire, self.backend.get_our_device())

    @cache_with_ttl(ttl=7200)
    def _request_bundle_ttl(self, jid: str, device_id: int) -> None:
        self.request_bundle(jid, device_id)

    @as_task
    def request_bundle(self, jid: str, device_id: int) -> Generator[Any, Any]:
        _task = yield  # noqa: F841
        bundle = yield self._nbxmpp("OMEMOPQ").request_bundle(jid, device_id)
        if is_error(bundle) or bundle is None:
            self._log.info("PQ bundle request failed: %s %s", jid, device_id)
            return
        try:
            self.backend.build_session(jid, _to_lib_bundle(cast(WireBundle, bundle)))
        except Exception as error:
            self._log.error("PQ session build failed: %s", error)
            return
        self._send_key_transport_message("chat", jid, [device_id])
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

    def set_devicelist(self, devicelist: list[int] | None = None) -> None:
        devices: set[int] = {self.backend.get_our_device()}
        if devicelist is not None:
            devices.update(devicelist)
        self._nbxmpp("OMEMOPQ").set_devicelist(devices)

    @cache_with_ttl(ttl=7200)
    def _request_device_list_ttl(self, jid: str) -> None:
        self.request_devicelist(jid)

    @as_task
    def request_devicelist(self, jid: str | None = None) -> Generator[Any, Any]:
        _task = yield  # noqa: F841
        if jid is None:
            jid = self._own_jid_str
        devicelist = yield self._nbxmpp("OMEMOPQ").request_devicelist(jid=jid)
        if is_error(devicelist) or devicelist is None:
            devicelist = []
        self._process_devicelist_update(jid, cast(list[int], devicelist))

    @event_node(Namespace.OMEMO_PQ_DEVICES)
    def _devicelist_notification_received(
        self,
        _client: types.NBXMPPClient,
        _stanza: Message,
        properties: MessageProperties,
    ) -> None:
        assert properties.pubsub_event is not None
        if properties.pubsub_event.retracted:
            return
        devicelist = cast(list[int], properties.pubsub_event.data or [])
        self._process_devicelist_update(str(properties.jid), devicelist)

    def _process_devicelist_update(self, jid: str, devicelist: list[int]) -> None:
        own_devices = self._client.jid.bare_match(jid)
        if own_devices:
            jid = self._own_jid_str
            if self.backend.get_our_device() not in devicelist:
                self.set_devicelist(devicelist)
                return
        self.backend.update_devicelist(jid, list(devicelist)[:128])
        self._request_bundles_for_new_devices(jid)

    def clear_keylist(self) -> None:
        self.backend.update_devicelist(
            self._own_jid_str, [self.backend.get_our_device()]
        )
        self.set_devicelist()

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
        include_classic = False
        try:
            if self._client.get_module("OMEMO") is not None:
                include_classic = True
        except Exception:
            pass

        query = (
            (
                XmppUriQuery.MESSAGE.value,
                build_omemo_pq_uri_params(
                    identities, include_classic_sid=include_classic
                ),
            )
            if identities
            else None
        )
        return jid.new_as_bare().to_iri(query)

    def cleanup(self) -> None:
        BaseModule.cleanup(self)
        del self._backend

