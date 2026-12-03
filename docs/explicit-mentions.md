# Intentional Mention Markup

The development branches in Gajim and python-nbxmpp implement the client side
of [XEP-0513 0.1.1](https://xmpp.org/extensions/attic/xep-0513-0.1.1.html).
The protocol is experimental. This is a coordinated change, not a plugin that
guesses names. Only the new markup/span format is read and written: there is
no 0.1.0 wire/API compatibility, dual sending or automatic protocol downgrade.

## User Interaction

Choose a participant from `@` completion or the participant's mention action.
The editor attaches the selected identity to the text; typing or pasting an
identical name does not manufacture a reference. A participant's stable
occupant ID is required in a room advertising XEP-0421. Missing IDs never
fall back to room/nickname or real JIDs. One-to-one mentions are not supported.

Recent nicknames and known offline members share one suggestion per identity.
Current participants take precedence over old nicknames, and absent participants
have an offline indicator. Different known identities are not merged merely
because they used the same nickname.

Completion also offers room, active-room, role, affiliation, and known hat
targets. Affiliations use the plural identifiers #owners, #admins and #members.
Server/space mentions and the old room mention permission forms are not used.
An unavailable mention does not discard the draft.

Annotations follow insertions before them. Editing inside one removes the
reference without deleting the remaining text. Undo/redo, including grouped
text edits, preserve the selected identity. The input context menu can remove
a mention while keeping the text; the removed 0.1.0 noping toggle is absent. Drafts and message corrections retain annotations.
Removing all mentions includes hidden targets, and clearing the message cannot
carry those targets into a subsequent message.

Valid visible ranges are underlined and bold. The message's mention button
lists every target, including hidden/range-less mentions; tooltips expose the
actual identity rather than treating its displayed name as proof.

Group targets use readable, translated names in the list, with a distinct label
for active-only room mentions. A hat URI remains visible, and tooltips retain
the complete group identifier and target URI.
Unknown groups are marked as unknown rather than guessed from sender-chosen text.

Unicode ranges are mapped to Pango byte offsets only at rendering time. Reply
fallbacks, quoted blocks, `/me`, and truncated/read-more messages preserve
their own coordinate transforms.

## Notifications and Room Policy

One resolver supplies conversation highlighting, unread highlights, and
mention-related notification decisions. Explicit metadata takes precedence
over the legacy name heuristic. Invalid explicit metadata cannot fall back to
accidental name matches. Activity state and the local group preference control
mention notifications. Unverifiable targets and unknown groups never produce
a mention ping. Parsing budgets remain local defenses, not old server policy.
Ordinary all-message notification and mute policy remain in their existing
notification paths.

Group chat settings expose implicit-name matching and group notifications.
There are no mention permission IQs, broadcasts, caches or configuration forms:
0.1.1 removed that protocol. Ordinary MUC permissions remain unchanged.

## Encryption

Body-only OMEMO does not protect mention metadata. Sending explicit mentions
with OMEMO is disabled by default. The first send asks whether to allow visible
recipient identities for this and future messages in that conversation. No is
the default; closing the dialog also leaves the setting and draft unchanged.
Yes stores consent for that conversation and retries only the unchanged draft
in the original chat, with connection, joined-room and OMEMO trust checks
still in place.

To change or revoke consent, open the group chat's details and choose
Settings under Personal Settings, then Send Explicit Mentions with OMEMO.
This is not in the application's general Preferences or one-to-one contact
details, since 0.1.1 individual mentions are MUC occupant-ID references.
The message text stays encrypted; this choice applies to mention identities,
not to sending the message in plaintext. Both the UI and encryption module
guard this path. The metadata is also not authenticated with the body.
There is no silent plaintext fallback or silent removal of mentions.
Unverified encryption plugins cannot send explicit mentions. OpenPGP follows
its existing full-payload encryption path; live interoperability still needs
verification before release.

## Storage and Scope

Archive schema 21 adds a nullable original count and a child mention table.
Existing messages retain `None` (no explicit metadata); an empty parsed list
with a wire count is a different state. Normal archive loading eagerly loads
mentions, including corrections. The additive migration also handles legacy
imports that already create tables from the current model. The existing
archive backup policy is unchanged. Ordinary upstream drafts need no conversion. Profiles from the archived
0.1.0 development branch are not upgraded automatically: use a fresh test
profile, or use that archived branch's offline rollback tool on a backup before
opening the profile with this branch. Do not mix the two experimental schema-21
table layouts. No installed profile is changed by this migration work.

### Offline Rollback for Testing

`scripts/rollback_explicit_mentions.py` is a separate, standard-library-only
recovery tool for this experimental migration, not general Gajim downgrade
support. It accepts only the expected archive schema 21 and returns it to 20.
It is never run automatically. Prefer trying it on a copy first.

Inspect an explicitly selected archive without modifying it:

```sh
python3 scripts/rollback_explicit_mentions.py /path/to/logs.db
```

To apply, fully quit Gajim using that archive (closing its window may leave it
running in the tray), then explicitly confirm:

```sh
python3 scripts/rollback_explicit_mentions.py /path/to/logs.db \
  --apply --gajim-stopped
```

The tool creates a unique, owner-readable backup next to the archive using
SQLite's backup API, including committed data in a WAL. `--backup /new/file.db`
selects another backup location; existing files are never overwritten. Stop
other tools using the archive too. The confirmation is an operator assertion,
not a cross-platform process detector; a reserved write transaction prevents
concurrent writers throughout inspection, backup and rollback.

Rollback drops `mention` (including its index), removes `message.mention_count`,
removes the extra `mentions` key from stored contact drafts so the old `Draft`
constructor can read them, and sets `PRAGMA user_version=20` in one transaction.
Message bodies, identifiers, corrections, other archive data, draft text and
draft reply references are preserved. Mention metadata is lost in the downgraded
archive but remains in the backup. Unexpected versions, schema dependencies,
draft formats, integrity failures or a busy writer cause refusal. An error after
DDL rolls back the transaction and keeps the complete backup.

Use the unpatched application after rollback: this development branch would
simply migrate schema 20 to 21 again. Re-upgrading does not reconstruct removed
metadata; retain the backup. This tool does not downgrade `settings.sqlite`,
undo account/server changes, remove preferences, or revert encryption keys.
SQLite 3.35 or newer is required. Do not copy a backup over an open database or
manually delete its `-wal`/`-shm` files.

Implemented optional group families are channel, all roles and affiliations,
and hats. Server and XEP-0503 space groups are not advertised or resolved. Historical group
highlighting uses the available current room context, not a reconstructed
snapshot of past roles. Mentions spanning separately rendered blocks remain
inspectable even if they have no inline highlight in those blocks.

## Review and Release Gates

The paired nbxmpp branch is required; released nbxmpp 7.5.0 does **not** contain
the new API. Merge/release coordination must establish its release number and
then update Gajim's dependency declarations and runtime minimum together.
Version numbers have deliberately not been assigned on behalf of maintainers.
Do not distribute the development wheels as normal upstream releases.

The `test-pyright` and `test-unittest` CI jobs install nbxmpp from its official
repository. `NBXMPP_REF` defaults to `master` in `.gitlab-ci.yml` and can be
overridden with a CI/CD variable to test a coordinated nbxmpp change. Use a full
commit SHA for reproducible results. The matching change is
[python-nbxmpp !115](https://gitlab.com/gajim/python-nbxmpp/-/merge_requests/115),
whose head is also available as `refs/merge-requests/115/head` in that repository.
Remove the override once the change is merged into `master`. Pipelines run in
the parent project need the same override until then; they do not inherit the
fork's project variables. This setting does not change package dependencies.
The unit-test job runs under Xvfb so that the real GTK widget tests execute on
headless runners. The test image definition includes Xvfb and xauth; the job
installs them when using an older image until it is rebuilt.

Automated tests exercise the real GTK text buffer and rendering widgets,
archive migration/reopen/corrections, completion, shared recipient decisions,
0.1.1 outgoing markup spans, rejection of old XML, and the actual OMEMO
cleanup helper with markup allowlisting. They do
not replace an interoperability run with another 0.1.1 client in an
occupant-ID-capable MUC. No production profile or server account was
used in these tests. Keyboard/accessibility review in the complete app and
live OMEMO/OpenPGP verification remain release gates.

Implementation and tests were developed by Iulia Limen, an OpenAI Codex
agent, under Michele Renda's human supervision. AI involvement must remain
disclosed when submitting the coordinated merge requests.
