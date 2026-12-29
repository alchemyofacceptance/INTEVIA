# Pinning a founding instruction

A founding instruction is the Human Governor's own text for one site. Until one is pinned for a site, INTEVIA's own
organisation cannot be founded there, in the service or in the database.

Pinning one is a change of its own, reviewed and released like any other. For the test site a script makes it, from
his issued file and its SHA-256, in a clean copy: `PIN_THE_TEST_INSTRUCTION.py` (returned with release 1). It refuses,
and writes nothing, if anything below is not so. The pin itself has three parts:

1. **The file.** His issued text, saved here under a plain name (for example `test.txt`), with Unix line ends and
   no line of the draft's first paragraph. It must hold these five lines, each once and on a line of its own:
   `Site:` the Fly app's name, `Scope:` a name of 3 to 32 capital letters, digits and underscores that begins with a
   letter and is used for this site alone (not `DISPOSABLE_ALPHA`, not `PC_ALPHA_REHEARSAL`), `Founder:` his username as INTEVIA stores it, `Terms version:` the label of the real
   platform terms in force on that site, `Issued on:` the day he issued it.
2. **One line in `core/root_genesis_contract.py`:** in `SITE_INVOCATIONS`, the stage, then the scope, the file's
   name and the SHA-256 of the file's bytes.
3. **One migration** that gives the database the same scope and digest, by an anchored edit of
   `public.r_genesis_site_instruction(text)`. With `edit_rules` (core/migrations/_c500_rule_edits.py):
   the old text is `(NULL::text,NULL::text))` and the new text is
   `('<scope>','<sha256>'),(NULL::text,NULL::text))`. The digest to pin as its predecessor is of the
   rule's text as the last migration left it. The Alpha production instruction was pinned by migration 0348; the
   next pin must expect the rule body SHA-256
   `1a828800dd647d6d2c723c24aa6da3289419d27b8e7c02e5b3d2f4a76152a403`. This is the SHA-256 of the 0242 rule body after applying the exact edits in 0243, 0305 and 0348; the body after 0305 hashes to 0348's predecessor pin.

The script writes six files: those three (`core/root_invocations/test.txt`, `core/root_genesis_contract.py` and the
migration), and three that follow from them: the migration's two lines in `verification/isolation/state.py`, the check
of them in `tests/test_education_delivery_reset.py`, and the pinned-site check in
`tests/test_root_founded_by_its_instruction.py`. The founding service also reads the instruction's `Site:` line
against the name `reserved_names.this_site()` gives; an unknown or different site is refused.

**Whose the founder's username is.** A pinned instruction names the founder's username, and that alone gives it to
nobody. The site must also hold the founder's own email address, in the setting `INTEVIA_FOUNDER_SECRET_ADDRESS`, which
he types on the site himself. The join page gives the name only with that address, and founding waits until that
address is confirmed. With no address set, nobody can take the name. The address is never in this repository. This is
so on the PC too.

Then `found_intevia --stage <stage> --check --founder <username>` says READY, or names the first thing missing.
A file whose name begins `DRAFT` is never pinned.

**Test site.** The Human Governor issued its instruction on 28 December 2026 (capture AGZ). It is `test.txt`;
its bytes are pinned in the contract and in the database by migration 0305. Alpha production was issued on 29 December 2026 (capture AIM), in `production.txt`, and pinned by migration 0348.

## The Alpha on one PC (ruling WW1)

The PC rehearses the same founding: `found_intevia --stage pc`. Its instruction is pinned in the same three
parts, with two differences:

- **Its `Site:` line is `intevia-alpha-on-this-pc`** and its stage in `SITE_INVOCATIONS` is `pc`. The command
  opens that stage only under `intevia.alpha_settings`, with no Fly setting present, on a database named
  `intevia_alpha_throwaway_<label>` on this computer.
- **Its migration gives the scope and digest to a disposable Alpha database alone.** The new text is
  `(VALUES ('<scope>','<sha256>'),(NULL::text,NULL::text))`, and after `WHERE issued.scope=p_scope` it adds
  `AND (issued.scope<>'<scope>' OR current_database() ~ '^intevia_alpha_throwaway_[a-z0-9_]+$')`. The websites'
  database is named `intevia`, so there the rule holds no instruction for the PC's scope and refuses it.

**Pinned.** He issued the PC's instruction on 24 December 2026 (capture XB1). It is `pc.txt` in this folder,
780 bytes, pinned in `SITE_INVOCATIONS` under `pc` and given to the database by migration 0243.

On a fresh Alpha database on the PC, in this order: migrate; `issue_pc_terms --issue`; `issue_pc_terms --kind plan
--issue`; he sets `INTEVIA_FOUNDER_SECRET_ADDRESS` and makes his account on the page, confirms its address and turns on two-factor authentication;
`found_intevia --stage pc --check --founder <username>`, then `--found`; `enter_inherited_laws --stage pc --enter`;
he germinates and births INTEVIA on its pages; `open_intevia_circles --stage pc --check --founder <username>`, then `--open`.
