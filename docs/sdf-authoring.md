# SDF authoring guide

The Service Definition File holds everything service-specific: documents, application fields, rules, parameters,
reference lists and error messages (BRD Sections 10-13). The engine has no service-specific code.

## Lifecycle

1. **Draft:** clone the effective release (`POST /v1/releases {from_version, version}` or dashboard > SDF releases).
2. **Edit:** edit entities in the draft (`PUT /v1/releases/{v}/{kind}/{key}`). Validation rejects unknown document types, error codes,
   document roles in expressions, and expressions that do not parse. Rule versions are bumped automatically when a rule changes.
3. **Submit:** `status: submitted`. This needs an SDF author.
4. **Approve:** an administrator sets `status: approved` with `effective_from`. Applications submitted on or after that time use
   the release; earlier submissions keep the release that was effective on their `submission_date`. Applications may pin `sdf_version`.
5. **Retire:** an administrator retires the release when it is no longer needed.

Every change is in `entity_history` and the audit trail. Use `GET /v1/releases/{v}/diff` to compare a release with its parent.

## Rule expression language (BRD 10.5)

| Construct | Meaning |
|---|---|
| `doc('ROLE').field` | extracted field of the attachment in slot ROLE (first file); `.attached`, `.count`, `.doc_type`, `.confidence`, `.stamp`, `.signature`, `.issuer`, `.text` |
| `app.field`, `app.applicant.emirates_id` | application data / applicant |
| `submission_date`, `Pnn`, `Lnn` | reference date, parameters, reference lists |
| `== != < <= > >= IN NOT IN AND OR NOT` | comparisons coerce dates, numbers and normalised strings (`'UAQ 41235' == 'UAQ-41235'`); `IN` is fuzzy for strings |
| `X -> Y` | NOT_APPLICABLE when X is false |
| `~=` / `name_match(a, b)` | bilingual, transliteration-aware name match (P04 match, P05-P04 grey band, which gives UNCERTAIN) |

Functions (`GET /v1/dsl/functions`): `exists count latest files signed stamped name_match name_sim all_names_match id_exact owner_matches
within_pct contains_any all_in has_blocked_word contains matches register register_exists mentions vlm_classify vlm_scene
vlm_content_screen iban_valid eid_valid compatible age days_between months_between days_until days_since covers date number lower
len abs min max sum coalesce if param any_true all_true`.

**Three-valued semantics.** Missing or unreadable evidence gives *unknown* and the rule becomes UNCERTAIN, which means REFER. Evidence
below the confidence threshold gives UNCERTAIN. A rule that only depends on a missing document is NOT_APPLICABLE, and the
completeness rules report the missing document instead.

Examples (from `sdf/expressions/pilot.yaml`):

```text
SRV_02-R01   doc('VEHICLE_OWNERSHIP').vehicle_type IN L14
BP02-R01     max(doc('PROJECT_LETTER').area_m2, doc('ARCH_DRAWINGS').built_up_area_m2, coalesce(doc('PROPOSED_SKETCH').area_m2, 0), app.built_up_area_m2) <= P19
ED01-R01     register('permits', app.building_permit_no).status == 'active' AND register('permits', app.building_permit_no).parcel_id == app.parcel_id
SR_TAD_1-R06 name_match(doc('INSURANCE_DOCUMENT').insured_name, doc('TRADE_LICENSE_COPY').trade_name_en) AND covers(doc('INSURANCE_DOCUMENT').start_date, doc('INSURANCE_DOCUMENT').expiry_date, app.start_date, app.end_date)
ECO-IBDAA-R07 exists(doc('IBDAA_LOGO')) -> vlm_content_screen(doc('IBDAA_LOGO'))
```

## Plain-language rules and the agents

- A rule **without** an expression is evaluated by the **rule-judge agent**. The LLM gets the condition, the application data and the
  extracted fields of the rule's input documents, and returns `result / confidence / evidence`. A null result, or a confidence below
  P02, gives UNCERTAIN, which means REFER.
- The **rule-compiler agent** (`POST /v1/rule-compiler`, or "Propose expression" in the dashboard) drafts an expression from the condition,
  with the service's roles and fields, parameters, lists and the function catalogue as context. It validates the draft (parser plus symbol
  check) and falls back to pattern-based translation. An author always reviews the proposal before saving it.

## Regenerating from the BRD

```bash
python tools/brd_to_sdf.py "BRD - IDP for Digital Umm Al Quwain v0.4.docx"
```

This writes `sdf/seed/*.json`. Curated content lives in `sdf/expressions/*.yaml` (expressions, list values, title aliases, platform
rules G32/G33) and is merged on first start of an empty registry. To load a new BRD version into a running system, use
`GET /v1/releases/{v}/export` and `POST /v1/releases/{draft}/import`.
