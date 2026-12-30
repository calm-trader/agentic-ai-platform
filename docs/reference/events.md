# Evidence events

[Up: all pages](../index.md) · How the chain works: [evidence](../how-it-works/evidence.md) · The
code: [`events.py`](../../src/causeway/evidence/events.py)

Each event has an open part and a protected part. The open part may hold only the fields below.
Another field is an error. Every event also carries its time, tenant, run, actor, and where it
applies the action and a keyed reference to the person it is about.

Your own events start with `app.`. They have no open fields at all: everything you record goes
into the protected part.

<!-- fact:events.table -->

| Event | What its open part may hold |
| --- | --- |
| `delegation.attenuated` | `capabilities`, `depth` |
| `delegation.minted` | `agent_version`, `break_glass`, `capability_count`, `delegation_id`, `policy_version`, `purpose`, `question_set_version` |
| `delegation.rejected` | `public_code` |
| `disclosure.recorded` | `certain`, `purpose` |
| `evidence.export_requested` | `format`, `include_protected` |
| `evidence.exported` | `event_count`, `format`, `head`, `include_protected`, `request_sequence` |
| `hold.lifted` | `hold_id` |
| `hold.set` | `hold_id` |
| `human.approval_requested` | `approval_id`, `queue`, `quorum` |
| `human.custody_read` | `returned`, `scope`, `target` |
| `human.emergency_review_opened` | `approval_id`, `queue`, `review_by` |
| `human.packet_opened` | `approval_id`, `packet_digest` |
| `human.queue_read` | `approval_id`, `returned` |
| `human.settlement` | `happened` |
| `human.vote_cast` | `approval_id`, `late`, `outcome` |
| `judgment.board_deliberated` | `members`, `outcome` |
| `judgment.falsification` | `refuted`, `suite`, `verdict` |
| `memory.read` | `delegation_id`, `pages`, `public_code`, `purpose`, `returned_count`, `scope` |
| `memory.written` | `delegation_id`, `operation`, `public_code`, `purpose`, `scope` |
| `model.answered` | `call_id`, `charged_tokens`, `input_tokens`, `late`, `latency_ms`, `model_id`, `output_tokens`, `purpose` |
| `model.called` | `call_id`, `clear_label_count`, `instead_of`, `model_id`, `model_version`, `provider`, `purpose`, `question_count`, `reserved_tokens`, `tokenised_count`, `validation_state`, `withheld_count` |
| `model.refused` | `call_id`, `charged_tokens`, `late`, `latency_ms`, `lost`, `model_id`, `public_code`, `purpose` |
| `platform.started` | `agent_version`, `app`, `capability_count`, `capability_ids`, `code`, `default_retention`, `environment`, `formerly`, `judge_offline`, `model_cards`, `model_catalog_digest`, `policy_digest`, `policy_packs`, `policy_version`, `profile`, `profile_version`, `proof`, `registry_digest`, `release`, `retired`, `signer_algorithm`, `store_durable`, `successors`, `tag_key_check`, `use_case_id`, `waiting_under_other_build`, `waivers`, `waivers_ended` |
| `policy.denied` | `closed`, `public_code`, `retryable` |
| `policy.evaluated` | `decision_id`, `effect`, `policy_version`, `tier_reached` |
| `protected.disposed` | `action_count`, `action_ids`, `count`, `disposed_class`, `refs`, `run_count`, `run_ids` |
| `protected.hidden_value_written` | `purpose` |
| `protected.read` | `ref`, `source_event_type`, `source_sequence` |
| `retrieval.performed` | `pages`, `returned`, `switches`, `withheld` |
| `retrieval.withdrawn` | `page` |
| `run.failed` | `active_seconds`, `agent_version`, `model_calls`, `model_tokens`, `open_model_calls`, `policy_version`, `question_set_version`, `status`, `step`, `steps`, `tool_calls`, `unmeasured_model_calls`, `workflow`, `workflow_version` |
| `run.finished` | `active_seconds`, `agent_version`, `model_calls`, `model_tokens`, `open_model_calls`, `policy_version`, `question_set_version`, `status`, `step`, `steps`, `tool_calls`, `unmeasured_model_calls`, `workflow`, `workflow_version` |
| `run.paused` | `active_seconds`, `agent_version`, `model_calls`, `model_tokens`, `open_model_calls`, `policy_version`, `question_set_version`, `status`, `step`, `steps`, `tool_calls`, `unmeasured_model_calls`, `workflow`, `workflow_version` |
| `run.resumed` | `agent_version`, `policy_version`, `question_set_version`, `workflow`, `workflow_version` |
| `run.started` | `agent_version`, `case_form`, `case_kind`, `case_ref`, `policy_version`, `question_set_version`, `workflow`, `workflow_version` |
| `store.checkpoint` |  |
| `switch.changed` | `off`, `scope` |
| `tool.action_duplicate` | `case_part`, `original_action_id` |
| `tool.action_not_executed` | `duration_ms` |
| `tool.action_observed` | `fact` |
| `tool.action_proposed` | `capability`, `capability_version`, `parties`, `purpose`, `risk_tier` |
| `tool.action_reconciled` | `fact`, `landed`, `read`, `verified` |
| `tool.action_stale` | `public_code`, `retryable` |
| `tool.action_started` | `capability`, `decision_id`, `waiver` |
| `tool.action_succeeded` | `capability`, `duration_ms`, `verified` |
| `tool.action_unknown` | `cause`, `duration_ms` |
| `tool.action_unverified` | `capability`, `duration_ms`, `verified` |
| `tool.reply_observed` | `fact`, `verified` |

<!-- /fact -->
