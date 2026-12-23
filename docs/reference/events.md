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
| `delegation.attenuated` | `algorithm`, `break_glass`, `capabilities`, `capability_count`, `child_run_id`, `delegation_id`, `depth`, `expires_at`, `key_id`, `parent_hash`, `purpose` |
| `delegation.minted` | `algorithm`, `break_glass`, `capabilities`, `capability_count`, `child_run_id`, `delegation_id`, `depth`, `expires_at`, `key_id`, `parent_hash`, `purpose` |
| `delegation.rejected` | `public_code` |
| `disclosure.recorded` | `capability`, `capability_version`, `certain`, `field_count`, `purpose`, `recipient_kind` |
| `evidence.exported` | `event_count`, `format`, `include_protected` |
| `hold.lifted` | `hold_id` |
| `hold.set` | `hold_id` |
| `human.approval_requested` | `action_digest`, `after_the_fact`, `approval_id`, `capability`, `expires_at`, `packet_digest`, `queue`, `quorum`, `risk_tier` |
| `human.emergency_review_opened` | `action_digest`, `after_the_fact`, `approval_id`, `capability`, `expires_at`, `packet_digest`, `queue`, `quorum`, `review_by`, `risk_tier` |
| `human.packet_opened` | `action_digest`, `after_the_fact`, `approval_id`, `capability`, `expires_at`, `packet_digest`, `queue`, `quorum`, `risk_tier` |
| `human.queue_read` | `approval_id`, `returned` |
| `human.vote_cast` | `action_digest`, `after_the_fact`, `approval_id`, `auth_strength`, `capability`, `expires_at`, `key_id`, `late`, `outcome`, `packet_digest`, `queue`, `quorum`, `risk_tier` |
| `judgment.answered` | `call_sequence`, `capability`, `clear_label_count`, `cost_usd`, `input_tokens`, `latency_ms`, `model_id`, `model_version`, `offline`, `output_tokens`, `provider`, `purpose`, `question_count`, `question_set`, `question_set_version`, `role`, `tokenised_count`, `validation_state`, `withheld_count` |
| `judgment.board_deliberated` | `case_id`, `disagreement`, `members`, `model_id`, `outcome`, `veto` |
| `judgment.falsification` | `model_id`, `refuted`, `suite`, `suite_version`, `test_count`, `verdict` |
| `judgment.requested` | `call_sequence`, `capability`, `clear_label_count`, `cost_usd`, `input_tokens`, `latency_ms`, `model_id`, `model_version`, `offline`, `output_tokens`, `provider`, `purpose`, `question_count`, `question_set`, `question_set_version`, `role`, `tokenised_count`, `validation_state`, `withheld_count` |
| `memory.read` | `delegation_id`, `public_code`, `purpose`, `returned_count`, `scope` |
| `memory.written` | `delegation_id`, `expires_at`, `operation`, `public_code`, `purpose`, `scope` |
| `model.answered` | `call_sequence`, `capability`, `clear_label_count`, `cost_usd`, `input_tokens`, `latency_ms`, `model_id`, `model_version`, `offline`, `output_tokens`, `provider`, `purpose`, `question_count`, `question_set`, `question_set_version`, `role`, `tokenised_count`, `validation_state`, `withheld_count` |
| `model.called` | `call_sequence`, `capability`, `clear_label_count`, `cost_usd`, `input_tokens`, `latency_ms`, `model_id`, `model_version`, `offline`, `output_tokens`, `provider`, `purpose`, `question_count`, `question_set`, `question_set_version`, `role`, `tokenised_count`, `validation_state`, `withheld_count` |
| `model.refused` | `call_sequence`, `capability`, `clear_label_count`, `cost_usd`, `input_tokens`, `latency_ms`, `model_id`, `model_version`, `offline`, `output_tokens`, `provider`, `public_code`, `purpose`, `question_count`, `question_set`, `question_set_version`, `role`, `tokenised_count`, `validation_state`, `withheld_count` |
| `platform.started` | `app`, `capability_count`, `default_retention`, `environment`, `judge_offline`, `policy_digest`, `policy_packs`, `policy_version`, `profile`, `profile_version`, `registry_digest`, `signer_algorithm`, `store_durable`, `tag_key_check`, `use_case_id` |
| `policy.denied` | `action_digest`, `capability`, `capability_version`, `decision_id`, `policy_version`, `public_code`, `retryable`, `risk_tier` |
| `policy.evaluated` | `action_digest`, `capability`, `capability_version`, `decision_id`, `effect`, `fact_count`, `obligations`, `phase`, `policy_version`, `risk_tier`, `tier_reached` |
| `protected.disposed` | `action_count`, `action_ids`, `count`, `disposed_class`, `refs`, `run_count`, `run_ids` |
| `protected.hidden_value_written` | `purpose` |
| `protected.read` | `ref`, `source_event_type`, `source_sequence` |
| `retrieval.performed` | `delegation_id`, `filter_version`, `index_version`, `purpose`, `returned`, `withheld` |
| `run.failed` | `agent_version`, `cost_usd`, `delegation_id`, `domain`, `elapsed_seconds`, `error_class`, `policy_version`, `public_code`, `purpose`, `status`, `step`, `steps`, `tool_calls`, `workflow`, `workflow_version` |
| `run.finished` | `agent_version`, `cost_usd`, `delegation_id`, `domain`, `elapsed_seconds`, `error_class`, `policy_version`, `public_code`, `purpose`, `status`, `step`, `steps`, `tool_calls`, `workflow`, `workflow_version` |
| `run.paused` | `approval_id`, `cost_usd`, `elapsed_seconds`, `error_class`, `public_code`, `status`, `step`, `steps`, `tool_calls`, `workflow` |
| `run.resumed` | `approval_id`, `cost_usd`, `elapsed_seconds`, `error_class`, `public_code`, `status`, `step`, `steps`, `tool_calls`, `workflow` |
| `run.started` | `agent_version`, `app`, `break_glass`, `delegation_id`, `domain`, `environment`, `parent_run_id`, `policy_version`, `profile`, `profile_version`, `purpose`, `registry_digest`, `use_case_id`, `workflow`, `workflow_version` |
| `switch.changed` | `off`, `scope` |
| `tool.action_duplicate` | `action_digest`, `approval_id`, `break_glass`, `capability`, `capability_version`, `decision_id`, `delegation_id`, `domain`, `enhanced`, `original_action_id`, `policy_version`, `purpose`, `registry_digest`, `risk_tier` |
| `tool.action_not_executed` | `action_digest`, `approval_id`, `break_glass`, `capability`, `capability_version`, `decision_id`, `delegation_id`, `domain`, `duration_ms`, `enhanced`, `error_class`, `output_field_count`, `policy_version`, `purpose`, `registry_digest`, `result_class`, `risk_tier`, `verified` |
| `tool.action_proposed` | `action_digest`, `approval_id`, `break_glass`, `capability`, `capability_version`, `decision_id`, `delegation_id`, `domain`, `enhanced`, `policy_version`, `purpose`, `registry_digest`, `risk_tier` |
| `tool.action_reconciled` | `action_digest`, `approval_id`, `break_glass`, `capability`, `capability_version`, `decision_id`, `delegation_id`, `domain`, `duration_ms`, `enhanced`, `error_class`, `landed`, `output_field_count`, `policy_version`, `purpose`, `registry_digest`, `result_class`, `risk_tier`, `verified` |
| `tool.action_stale` | `action_digest`, `approval_id`, `break_glass`, `capability`, `capability_version`, `decision_id`, `delegation_id`, `domain`, `enhanced`, `policy_version`, `public_code`, `purpose`, `registry_digest`, `retryable`, `risk_tier` |
| `tool.action_started` | `action_digest`, `approval_id`, `break_glass`, `capability`, `capability_version`, `decision_id`, `delegation_id`, `domain`, `enhanced`, `policy_version`, `purpose`, `registry_digest`, `risk_tier` |
| `tool.action_succeeded` | `action_digest`, `approval_id`, `break_glass`, `capability`, `capability_version`, `decision_id`, `delegation_id`, `domain`, `duration_ms`, `enhanced`, `error_class`, `output_field_count`, `policy_version`, `purpose`, `registry_digest`, `result_class`, `risk_tier`, `verified` |
| `tool.action_unknown` | `action_digest`, `approval_id`, `break_glass`, `capability`, `capability_version`, `cause`, `decision_id`, `delegation_id`, `domain`, `duration_ms`, `enhanced`, `error_class`, `output_field_count`, `policy_version`, `purpose`, `registry_digest`, `result_class`, `risk_tier`, `verified` |
| `tool.action_unverified` | `action_digest`, `approval_id`, `break_glass`, `capability`, `capability_version`, `decision_id`, `delegation_id`, `domain`, `duration_ms`, `enhanced`, `error_class`, `output_field_count`, `policy_version`, `purpose`, `registry_digest`, `result_class`, `risk_tier`, `verified` |

<!-- /fact -->
