# Reproductions

Run `make gate` for the sequences and the check of every name here.
Run `make reproductions` for all the named tests, once per test including its parameter cases.
The long run includes studies and process tests.

R, V and W identify the three repair ledgers. X identifies the two proof repairs.
D identifies the case review in check E. N identifies the trial. N3, N4 and N6 still fail with string enums.
Names are relative to `tests/`. A row can share a test with another row.

| Row | What the case checks | Test |
|---|---|---|
| R001 | Refuse mapping keys that collide when cleaned or rendered. | `test_protect_vault.py::test_key_collision` |
| R002 | Mask a name seen only as a labelled key. | `test_protect_vault.py::test_learn_keys` |
| R003 | Check the return window under the refund lock in both starters. | `test_app_starters.py::test_refund_lock` |
| R004 | Check the channel again under the send lock. | `test_app_starters.py::test_send_lock` |
| R005 | Accept overdue evidence and refuse unsupported grounds. | `test_app_benefits_casework.py::test_ground` `test_app_benefits_casework.py::test_overdue` |
| R006 | Name unreadable events in a broken chain report. | `test_evidence_chain.py::test_unreadable` |
| R007 | Keep the verdict, head and events in one snapshot. | `test_cli_evidence.py::test_snapshot` |
| R008 | Count the exported rows and record success only after publication. | `test_evidence_chain.py::test_export_count` |
| R009 | Leave the final anchor name free after a failed write. | `test_evidence_chain.py::test_sync` |
| R010 | Reject an export timestamp with no zone. | `test_evidence_chain.py::test_naive` |
| R011 | Reject a lone surrogate before encoding. | `test_canonical.py::test_broken_text` |
| R012 | Keep a paid write recorded even if its output cannot be stored. | `test_outcome.py::test_paid` |
| R013 | Give equal looking decimal and text values different tokens. | `test_protect_vault.py::test_typed_token` |
| R014 | Keep the saved value intact when a resolved copy changes. | `test_protect_vault.py::test_resolved_copy` |
| R015 | Bound the work of rendering a large table. | `test_protect_vault.py::test_table_work` |
| R016 | Allow ordinary dotted prose separated by a slash. | `test_protect_detect.py::test_dotted_prose` |
| R017 | Give no pass when a review tried no sample. | `test_failures.py::test_nothing_tried` |
| R018 | Use the empty record system supplied by the caller. | `test_app_starters.py::test_empty_records` `test_app_client_service.py::test_empty_bank` `test_app_benefits_casework.py::test_empty_bureau` |
| R019 | Leave the final starter directory free after interruption. | `test_app_starters.py::test_interrupted_copy` |
| R020 | Include staff access to missing evidence in the intake. | `test_app_benefits_casework.py::test_contact` |
| R021 | Show only fields actually released in the benefits review. | `test_app_benefits_casework.py::test_release_preview` |
| R022 | Make no promise to preserve a benefit on first refusal. | `test_app_benefits_casework.py::test_first_refusal` |
| R023 | Give each review round its own letter key. | `test_app_benefits_casework.py::test_rounds` |
| R024 | Restore the previous live notice after a draft is withdrawn. | `test_app_benefits_casework.py::test_live_notice` |
| R025 | Return the recorded version on a payee retry. | `test_app_client_service.py::test_payee_retry` |
| R026 | Accept notice versions above three digits. | `test_app_benefits_casework.py::test_long_history` |
| R027 | Allow either order for random IDs within one millisecond. | `test_canonical.py::test_id_order` |
| R028 | Show the remaining refill count after the order changes. | `test_app_patient_access.py::test_refill_story` |
| R029 | Describe the change of version accurately in the payee story. | `test_app_client_service.py::test_payee_story` |
| R030 | Return the recorded payment status after the session ends. | `test_adapters_mcp.py::test_late_payment` |
| R031 | Keep an unreadable outcome uncertain. | `test_core2.py::test_duplicate` `test_adapters_tools.py::test_lost_store` `test_adapters_tools.py::test_outage_during_repeat` |
| R032 | Reject an explicit zero delegation lifetime. | `test_delegation_attenuation.py::test_zero_grant` |
| R033 | Expire grants and votes by elapsed time across a clock change. | `test_delegation_attenuation.py::test_elapsed_grant` `test_people.py::test_elapsed_votes` |
| R034 | Keep spent deciders visible and include any veto in the tally. | `test_people.py::test_spent` `test_people.py::test_veto_snapshot` |
| R035 | Refuse a rotated store path without creating a new ledger. | `test_cli_evidence.py::test_rotation` |
| R036 | Allow only one publisher to win a race for a proof. | `test_cli_controls_edge.py::test_overlap` |
| R037 | Keep a failed or unrun store review visible in release checks. | `test_cli_controls_edge.py::test_store` |
| R038 | Reject conflicting simulation inputs. | `test_cli_commands.py::test_ambiguous_scope` |
| R039 | Restrict queue and packet access because requester IDs are personal. | `test_people.py::test_packet_reader` |
| R040 | Allow a helper to keep equal scope. | `test_delegation_attenuation.py::test_equal_scope` |
| R041 | Bind the pack version to its digest. | `test_platform_start.py::test_a_changed_pack_needs_a_new_version` |
| R042 | Distinguish automatic omissions from deliberate skips. | `test_cli_controls_edge.py::test_automatic` |
| R043 | Match the original written token after a session expires. | `test_adapters_mcp.py::test_late_token` |
| R044 | Allow the approved read after signing in again. | `test_adapters_mcp.py::test_late_read` |
| R045 | Enforce the byte bound on the complete MCP frame. | `test_adapters_mcp.py::test_frame_limit` |
| R046 | Use the same visible tool names for export and dispatch. | `test_adapters_tools.py::test_visible_name` |
| R047 | Explain when a withheld field gives no usable token. | `test_adapters_tools.py::test_withheld_hint` |
| R048 | Reject empty session IDs and invalid lifetimes or votes. | `test_adapters_mcp.py::test_bad_session` |
| R049 | Reject empty key settings. | `test_core2.py::test_keyring` |
| R050 | Publish the anchor and public key together. | `test_cli_evidence.py::test_bundle` |
| R051 | Return JSON for a CLI usage error. | `test_cli_commands.py::test_json_usage` |
| R052 | Close the factory platform after a failed case lookup. | `test_cli_controls_edge.py::test_factory_closed` |
| R053 | Ignore unrelated documents that resemble policy packs. | `test_cli_commands.py::test_pack_kind` |
| R054 | Require an anchor when a verification key is supplied. | `test_cli_evidence.py::test_key` |
| R055 | Recheck the cited outcome, age and withdrawal before sending. | `test_speech.py::test_outcome_at_start` |
| R056 | Keep the original wording on a delivery repeat. | `test_core2_history.py::test_original_words` |
| R057 | Stop a request when the switch changes before dispatch. | `test_store_switches.py::test_late_stop` |
| R058 | Use the original start time and tier on recovery. | `test_core2_history.py::test_start` |
| R059 | Keep actual disclosures after a lost close and an incomplete lookup. | `test_core2_history.py::test_close_interrupted` |
| R060 | Keep the reported fields of each request. | `test_core2_history.py::test_close_interrupted` |
| R061 | Prevent a stale write from erasing a concurrent disclosure. | `test_core2_history.py::test_concurrent_reports` |
| R062 | Keep a simulation out of the requester’s live history. | `test_guard_steps.py::test_simulated_name` |
| R063 | Reject missing preview material instead of turning it into text. | `test_join_remaining.py::test_preview` |
| R064 | Detect subject marks written through a helper. | `test_core2.py::test_watched_mark` |
| R065 | Require a callable fetch on fact providers. | `test_join_remaining.py::test_provider` |
| R066 | Reject an unusable broker lifetime at startup. | `test_join_remaining.py::test_broker` |
| R067 | Flag a removed lookup even under the same version. | `test_core2_history.py::test_removed_lookup` |
| R068 | Keep the original permission ceiling after an incomplete reply. | `test_core2_history.py::test_late_output` |
| R069 | Reject duplicate or mismatched supervisor IDs. | `test_supervisors.py::test_duplicate_seats` `test_supervisors.py::test_wrong_seat` |
| R070 | Keep application evidence separate from a proposal. | `test_supervisors.py::test_draft_cannot_supply_evidence` |
| R071 | Preserve objections when averaging the board’s scores. | `test_supervisors.py::test_low_blocking_refutation` |
| R072 | Carry vetoes through to the policy decision. | `test_core2.py::test_prior_objection` |
| R073 | Reject invalid thresholds, weights and empty question sets. | `test_supervisors.py::test_invalid_board_settings` |
| R074 | Allow vetoes only on seats that can block. | `test_supervisors.py::test_explicit_veto` |
| R075 | Reject a hosted answer without a model name. | `test_judgment_answers.py::test_hosted_gaps` |
| R076 | Reject missing choices and extra object answers. | `test_judgment_answers.py::test_hosted_gaps` `test_judgment_answers.py::test_object_extra` |
| R077 | Settle usage even on malformed counts or unencodable text. | `test_model_gateway.py::test_judge_usage_fault` `test_model_gateway.py::test_reply_text_fault` |
| R078 | Charge at least the known portion of partial usage. | `test_model_gateway.py::test_partial_charge` |
| R079 | Reject cards with no served model, wrong kind or invalid ceiling. | `test_model_gateway.py::test_missing_role` `test_model_gateway.py::test_bad_card_terms` `test_model_gateway.py::test_missing_serves` `test_model_gateway.py::test_wrong_card_role` |
| R080 | Require explicit matching regions for fallback. | `test_model_gateway.py::test_unknown_residency` |
| R081 | Preserve unsupported claim findings in the example review. | `test_app_sparring_partner.py::test_all_finding_codes` |
| R082 | Stop expired runs before model use. | `test_core_start.py::test_expired_model` |
| R083 | Check the full proposal in the example review. | `test_app_sparring_partner.py::test_whole_proposal` |
| R084 | Refuse the old forget capability at declaration. | `test_memory_plane.py::test_retired_declaration` |
| R085 | Honour a stop committed before model reservation. | `test_core_start.py::test_model_stop` |
| R086 | Reject invalid page entitlements at ingestion. | `test_retrieval_gateway.py::test_page_sets` |
| R087 | Handle punctuation, short queries and other alphabets explicitly. | `test_retrieval_gateway.py::test_search_words` `test_retrieval_gateway.py::test_no_search_words` |
| R088 | Reject bad note lifetimes and drop expired text. | `test_memory_plane.py::test_task_lifetime` `test_memory_plane.py::test_read_drops_expired_text` |
| R089 | Resolve tier ties consistently and report confidence accurately. | `test_policy_decision.py::test_half_tier` `test_supervisors.py::test_risk_ties` |
| R090 | Reject duplicate suite IDs. | `test_falsify.py::test_duplicate_suite` |
| R091 | Both reviewer roles can file the review case. | `test_app_sparring_partner.py::test_reviewer_roles` |
| R092 | Keep the standard separate from evidence for a claim. | `test_app_sparring_partner.py::test_standards_are_separate` |
| R093 | Compare the validation reference before promotion. | `test_app_sparring_partner.py::test_a_validation_number_from_the_proposal_is_not_proof` |
| R094 | Keep rubric edits out of later judgments. | `test_supervisors.py::test_one_rubric_per_question` |
| R095 | Reject answers that contradict their distributions. | `test_judgment_answers.py::test_impossible_score` `test_judgment_answers.py::test_impossible_choice` |
| R096 | Reject conflicting adapter results. | `test_conformance_proof.py::test_contradiction` |
| R097 | Reject filtered collections and incomplete test runs. | `test_skills_checks.py::test_filtered_nodes` |
| R098 | Include blocked statements and built-ins in release review. | `test_skills_checks.py::test_blocked_builtins` |
| R099 | Reject a blank incident selector. | `test_skills_checks.py::test_blank_id` |
| R100 | Refuse to pass source lint with no paths. | `test_lint_inputs.py::test_no_paths` |
| R101 | Check registered statement delivery callbacks. | `test_lint_inputs.py::test_delivery` |
| R102 | Exercise callable lookups even when they test false. | `test_conformance_witnesses.py::test_false_lookup` |
| R103 | Keep timed out capability probes open. | `test_skills_checks.py::test_unanswered_probes` |
| R104 | Require a receipt before crediting masking. | `test_holes.py::test_missing_receipt` |
| R105 | Check the enclosing class in a card’s function name. | `test_changes.py::test_wrong_owner` |
| R106 | Require a real winner when testing a race. | `test_conformance_store_witnesses.py::test_all_workers_busy` |
| R107 | Detect missing pages and incomplete overviews. | `test_conformance_store_witnesses.py::test_short_pages` |
| R108 | Give a second connection credit only if one opened. | `test_conformance_store_witnesses.py::test_memory_scope` |
| R109 | Check the checkpoint save result as well as the event. | `test_conformance_store_witnesses.py::test_swap_result` |
| R110 | Show open calls and clear cancelled reviews in replay. | `test_skills_checks.py::test_open_call` |
| R111 | Include enabled built-ins in ordinary call coverage. | `test_conformance_witnesses.py::test_registered` |
| R112 | Claim an age check only when a fact has an age bound. | `test_conformance_witnesses.py::test_ages` |
| R113 | Use a genuinely additional role for the role probe. | `test_conformance_witnesses.py::test_admin` |
| R114 | Reject invalid import prefixes. | `test_lint_inputs.py::test_prefix` |
| R115 | Detect implicit unknown callback results. | `test_skills_checks.py::test_implicit_unknown` |
| R116 | Block undecided approvers even inside a list. | `test_skills_checks.py::test_unfinished_items` |
| R117 | Reject duplicate JSON keys in nested facts. | `test_skills_checks.py::test_duplicate_inputs` |
| R118 | Report incomplete resolution at the analysis limit. | `test_lint_inputs.py::test_limit` |
| R119 | Bind a waiver to its full path. | `test_skills_checks.py::test_waiver_identity` |
| R120 | Report capability coverage and qualifying facts in JSON. | `test_conformance_witnesses.py::test_facts` |
| R121 | Require a verdict even if the factory exits successfully. | `test_skills_checks.py::test_factory_exits` |
| R122 | Catch omitted or duplicate store checks. | `test_conformance_store_witnesses.py::test_incomplete_inventory` |
| R123 | Count each capability once across samples. | `test_conformance_witnesses.py::test_reach` |
| R124 | Distinguish a claimant limit from a claim limit. | `test_skills_checks.py::test_wrong_scope` |
| R125 | Keep live claims and consent across an eval reload. | `test_skills_evals.py::test_whole_office` |
| R126 | Leave no completed case after a failed edit. | `test_skills_evals.py::test_failed_edit` |
| R127 | Stop the chain check on persistent contention. | `test_conformance_store_witnesses.py::test_stuck_worker` |
| R128 | Refund only the payment named on the receipt. | `test_limits.py::test_named_payments` |
| R129 | Require credit on every measured dimension of a return. | `test_undo.py::test_every_dimension_counts` |
| R130 | Share a currency ceiling across spellings and capabilities. | `test_registry_touches.py::test_shared_currency_limit` |
| R131 | Distinguish selected handlers and bound arguments in a build. | `test_code_digest.py::test_selected_handler` |
| R132 | Keep dual control after another label is read. | `test_policy_decision.py::test_quorum` `test_policy_decision.py::test_extra_label` |
| R133 | Review the exception actually used. | `test_policy_decision.py::test_waiver` |
| R134 | Reject scalar text where a set of grants is required. | `test_core2.py::test_bounds` |
| R135 | Reject false text and impossible policy floors. | `test_policy_settings.py::test_bad_rule` |
| R136 | Refuse free prose as a record identifier. | `test_registry_strings.py::test_bound_id` |
| R137 | Reject asynchronous validators before use. | `test_registry_touches.py::test_async_validator` |
| R138 | Refuse duplicate output fields. | `test_registry_strings.py::test_duplicate_outputs` |
| R139 | Keep protected reads out of public sign-in. | `test_policy_settings.py::test_protected_read` |
| R140 | Exclude fields denied by the final decision from review. | `test_policy_decision.py::test_fields` `test_policy_decision.py::test_packet` |
| R141 | Keep private denial reasons private. | `test_policy_decision.py::test_private_code` |
| R142 | Flag broader disclosure and shorter retention. | `test_policy_diff.py::test_fact_reason_can_become_public` `test_policy_diff.py::test_shorter_retention` |
| R143 | Meet the calendar minimum for government logs. | `test_profile_government.py::test_security_logs_cover_thirty_months` |
| R144 | Recover a lost receipt without assuming a missing start. | `test_guard_crash.py::test_killed_while_lending` |
| R145 | Distinguish a pending verification from a failed one. | `test_inputs.py::test_recorded_states` |
| R146 | Keep control descriptions within the profile’s coverage. | `test_profile_loader.py::test_control_lists_match_the_profile` |
| R147 | Allow no execution on an incomplete decision. | `test_policy_decision.py::test_incomplete` |
| R148 | Reject invalid retention days before disposal. | `test_core2.py::test_schedule` |
| R149 | Reject impossible menus, lengths and patterns. | `test_registry_strings.py::test_bad_length` |
| R150 | Check label specific key duties on reads. | `test_policy_settings.py::test_read_key` |
| R151 | Diagnose extreme policy numbers at load time. | `test_inputs.py::test_extreme_policy_numbers` |
| R152 | Describe a queue change without promising a reroute. | `test_policy_diff.py::test_queue_advice_does_not_route_votes` |
| R153 | Reserve the key and spend the nonce at proposal. | `test_inputs.py::test_recorded_states` |
| R154 | Freeze the catalogue before use. | `test_profile_loader.py::test_catalogue_freeze` |
| R155 | Count actual calls without assuming parallel execution. | `test_inputs.py::test_batch_and_waiver` |
| R156 | Preserve the first retention minimum across builds. | `test_join_release.py::test_older_restart` `test_join_release.py::test_original_minimum` `test_join_release.py::test_unscheduled` |
| R157 | Stop displaced workers after tenant removal. | `test_join_release.py::test_removed_tenant` |
| R158 | Keep run ownership separate for apps sharing a store. | `test_core_start.py::test_two_apps` |
| R159 | Distinguish exact subjects for notes and checkpoints. | `test_core_start.py::test_wrong_owner` |
| R160 | Check the helper’s current scope before resuming. | `test_core_start.py::test_small_helper` |
| R161 | Block completion when another handle opens a pending request. | `test_core_start.py::test_finish_race` |
| R162 | Keep paid working time after a restart. | `test_join_account.py::test_restart` `test_join_account.py::test_live_clock` `test_join_account.py::test_unfinished` |
| R163 | Enforce the time ceiling through the last step. | `test_join_account.py::test_last_step` `test_join_account.py::test_time` |
| R164 | Record a refusal even on unencodable input. | `test_guard_run.py::test_unencodable` |
| R165 | Commit one start or resume with its checkpoint, even after a lost reply. | `test_core2.py::test_lost_checkpoint_event` `test_workflow_place.py::test_lost_answer` `test_workflow_place.py::test_race` `test_core_start.py::test_one_step_wins` |
| R166 | Refuse retrieval for a retired reader. | `test_core_start.py::test_retired_reader` |
| R167 | Refuse oversized searches before charging or marking. | `test_join_account.py::test_large_search` |
| R168 | Record a failed step when its callback returns nothing. | `test_core2.py::test_bad_step` |
| R169 | Bind workflow identity to its graph. | `test_core_start.py::test_duplicate_graph` `test_workflow_place.py::test_graph` |
| R170 | Clear pending work and keep the run ID on cancellation. | `test_core2.py::test_cancel_pending` |
| R171 | Use the supplied empty outbox. | `test_join_remaining.py::test_outbox` |
| R172 | Leave a live catalogue unchanged on a failed build. | `test_model_gateway.py::test_frozen_requirements` |
| R173 | Reject invalid lifetimes, model IDs and daily settings. | `test_join_remaining.py::test_settings` |
| R174 | Charge undeclared proposals. | `test_join_account.py::test_undeclared` |
| R175 | Reject negative retrieval charges. | `test_join_account.py::test_negative` |
| R176 | Report what ran and what usage was recorded. | `test_true_numbers.py::test_the_events_of_a_run_say_what_ran_and_what_it_used` |
| R177 | Return unused tokens only under the client’s contract. | `test_true_numbers.py::test_only_the_clients_promise_returns_tokens` |
| R178 | Keep one limit across renames and rollback. | `test_join_release.py::test_former_name` `test_join_release.py::test_unused_rollback` |
| R179 | Require measurements before enabling a new quantity limit. | `test_limits.py::test_new_quantity_limit` |
| R180 | Reject absent switch and hold choices. | `test_join_remaining.py::test_hold` `test_join_remaining.py::test_switch` |
| R181 | Reject a settlement with no answer. | `test_join_remaining.py::test_settlement` |
| R182 | Keep terminal checkpoints disposable with dollar-prefixed keys. | `test_core2.py::test_disposal_key` |
| R183 | Protect the outer write from a nested clock read. | `test_core_start.py::test_nested_read` |
| R184 | Keep all events supplied as an iterator. | `test_core2_history.py::test_batch` |
| R185 | Reject mismatched checkpoint events. | `test_core2.py::test_wrong_event` |
| R186 | Refuse a receipt belonging to a different action. | `test_core2_history.py::test_other_receipt` |
| R187 | Check open payments even if touches were omitted. | `test_core_start.py::test_missing_touches` |
| R188 | Keep emergency review open after expiry. | `test_policy_settings.py::test_expiry_is_no_vote` |
| R189 | Distinguish missing protected rows from disposal. | `test_core2.py::test_missing_detail` |
| R190 | Preserve permissions on unrelated files and aliases. | `test_join_remaining.py::test_alias` |
| R191 | Protect a winning backup when linking fails. | `test_backup.py::test_link_error` |
| R192 | Allow a hold before a run acquires an owner. | `test_core_start.py::test_early_hold` |
| R193 | Count local idle backup handles even through an alias. | `test_join_remaining.py::test_idle` `test_properties_replays.py::TestBoundaries::test_backup_peer` |
| R194 | Show only unanswered reviews and actual deciders. | `test_join_remaining.py::test_answers` |
| R195 | Reject duplicate or malformed store tags and numbers. | `test_store_codec.py::test_bad_tags` |
| R196 | Round trip exact duration limits. | `test_store_codec.py::test_duration_limits` |
| R197 | Keep routing questions within the supplied options. | `test_supervisors.py::test_routing_uses_the_supplied_options` |
| R198 | Record hosted calls at the gateway. | `test_judgment_answers.py::test_the_hosted_adapter_maps_a_proper_reply` `test_model_gateway.py::test_the_call_is_recorded_before_it_is_made` |
| R199 | Honour the explicit uncertainty setting. | `test_falsify.py::test_distinct_suites` |
| R200 | Count the seats in the default example board. | `test_app_sparring_partner.py::test_seat_count` |
| R201 | Require a Boolean withheld-count setting. | `test_retrieval_gateway.py::test_report_switch` |
| R202 | Keep each citation unique for its tenant. | `test_retrieval_gateway.py::test_citation_parts` |
| R203 | Recheck withdrawal before recording retrieval. | `test_core_start.py::test_withdrawn_read` |
| R204 | Measure fact age across repeated local hours. | `test_policy_settings.py::test_fold` |
| R205 | Keep missing verification and uncertain delivery distinct. | `test_evidence_chain.py::test_no_verification` `test_evidence_chain.py::test_uncertain` |
| R206 | Reject invalid positions and Boolean scores. | `test_supervisors.py::test_invalid_verdict` |
| R207 | Include catalogue and reader changes in worker selection. | `test_core_start.py::test_reader_release` |
| R208 | Reject unknown passing conditions at startup. | `test_conformance_proof.py::test_part_inventory` |
| R209 | Publish eval state without losing the last complete copy. | `test_skills_evals.py::test_stale_writer` |
| R210 | Require integer run limits. | `test_join_account.py::test_bad_count` |
| R211 | Keep a review case independent of caller edits. | `test_supervisors.py::test_separate_review_copies` |
| R212 | Reject a Boolean event count. | `test_evidence_chain.py::test_boolean_count` |
| R213 | Require whole page limits. | `test_retrieval_gateway.py::test_page_limit` |
| R214 | Refuse an unrelated fact question. | `test_app_starters.py::test_foreign_question` |
| R215 | Use the stated risk tier for a board judgment. | `test_supervisors.py::test_board_tier` |
| R216 | Reserve and settle daily and run charges together. | `test_core_start.py::test_atomic_bill` `test_join_account.py::test_reused_id` `test_join_account.py::test_atomic_open` |
| R217 | Observe that a composed prompt reaches the judge as one source. | `test_properties_replays.py::TestBoundaries::test_composed_prompt` |
| R218 | Only notes in this run and process are visible. | `test_memory_plane.py::test_fresh_plane` |
| R219 | Keep durable marks across restart even when the vault forgets the words. | `test_properties_replays.py::TestBoundaries::test_context_after_restart` |
| R220 | A copied note cannot be saved for later runs. | `test_memory_plane.py::test_retired_scope` |
| R221 | Check the documented limits on proof age and package drift. | `test_platform_start.py::test_the_delay_in_the_gate_does_not_expire_a_proof` `test_platform_start.py::test_a_test_tool_in_the_proof_is_no_difference` |
| R222 | Detect disagreement between actions, approvals and evidence. | `test_store_evidence.py::test_decisions` `test_store_evidence.py::test_lookup` |
| R223 | Let another writer set a stop during a party history scan. | `test_store_history.py::test_stop_during_scan` |
| R224 | Open emergency review when a condition is waived. | `test_inputs.py::test_batch_and_waiver` |
| V001 | Close orphaned calls as lost at the full reservation. | `test_c1.py::test_late` `test_c1.py::test_fallback_race` |
| V002 | Close a crashed run and repeat the case without repeating the payment. | `test_c1.py::test_late` `test_guard_crash.py::test_a_killed_workflow_continues_where_it_was` `test_guard_run.py::test_a_run_gets_past_a_proposal_its_store_lost` `test_workflow_place.py::test_payment` `test_workflow_place.py::test_held` `test_workflow_place.py::test_close` `test_workflow_place.py::test_handles` `test_workflow_place.py::test_replay` `test_workflow_place.py::test_raw` |
| V003 | Exclude downtime from active work. | `test_c1.py::test_dead_worker` `test_c1.py::test_last_call` |
| V004 | Keep the input of a blocked step on resume. | `test_c1.py::test_blocked` |
| V005 | Check time after the final scan. | `test_c1.py::test_last_scan` |
| V006 | Record the same budget on pause and checkpoint, then retire the writer. | `test_c1.py::test_pause` `test_workflow_place.py::test_paused_writer` |
| V007 | Keep failure evidence for undecodable exception text. | `test_c1.py::test_bad_text` `test_c1.py::test_unwritable_words` |
| V008 | Close waiting approvals with the run. | `test_c1.py::test_finish` `test_guard_run.py::test_an_end_that_broke_off_is_finished_by_the_next` `test_guard_run.py::test_what_waited_is_closed_with_the_run` |
| V009 | Stop work if the broker consumes the remaining time. | `test_c1.py::test_slow_broker` `test_c1.py::test_late_lock` |
| V010 | Measure a grant across the repeated hour in UTC. | `test_c1.py::test_fold` `test_c1.py::test_approval_across_fold` |
| V011 | Reject a credential that expired during the fold. | `test_c1.py::test_expired_across_fold` |
| V012 | Keep loans in the window across the spring jump. | `test_c1.py::test_window_across_spring` |
| V013 | Use the later clock for workers of one app. | `test_c1.py::test_second_clock` |
| V014 | Record refusal at the daily token limit. | `test_c1.py::test_daily` |
| V015 | Preserve an outage when fallback costs too much. | `test_c1.py::test_outage` |
| V016 | Keep reported usage even for a different serving model. | `test_c1.py::test_wrong_model` |
| V017 | Count an undeclared statement against the call ceiling. | `test_c1.py::test_statement` |
| V018 | Forbid a checkpoint refund of used calls or a step charge for a refused resume. | `test_c1.py::test_refund` `test_workflow_place.py::test_held` |
| V019 | Keep the account size independent of call count. | `test_c1.py::test_account_stays_small` |
| V020 | Hold a business key across conversations. | `test_keys.py::test_sign_in` `test_keys.py::test_restart` |
| V021 | Return known status after pipe expiry. | `test_guard_round2.py::test_late` `test_guard_round2.py::test_renewed_status` `test_guard_round2.py::test_late_race` |
| V022 | Return a recorded success with no calls left. | `test_guard_round2.py::test_ceiling` |
| V023 | Close a waiting payment after restart. | `test_guard_round2.py::test_close` `test_guard_round2.py::test_close_race` |
| V024 | Keep the approved read across a fresh sign-in. | `test_guard_round2.py::test_read` |
| V025 | Report a pre-start outage as safe to retry. | `test_guard_round2.py::test_outage` |
| V026 | Give usable advice at the last call. | `test_guard_round2.py::test_last` `test_guard_round2.py::test_outage_limit` |
| V027 | Block payment through a read-only workflow step. | `test_guard_round2.py::test_wrong_step` `test_guard_round2.py::test_payment_step` `test_guard_round2.py::test_guard_step` |
| V028 | Keep an approval when the clerk gains a role. | `test_guard_round2.py::test_roles` |
| V029 | Prevent a different app from settling the payment. | `test_guard_round2.py::test_foreign` `test_cross.py::test_other` `test_cross.py::test_own` `test_cross.py::test_running` |
| V030 | Refuse a statement based on another app’s action. | `test_guard_round2.py::test_citation` |
| V031 | Keep mandatory facts even in an emergency. | `test_scalar_controls.py::test_emergency` |
| V032 | Use the decision tier for asking and falsifying. | `test_cross.py::test_required` `test_cross.py::test_tier` |
| V033 | Carry the actual page class into model admission. | `test_guard_round2.py::test_strong_memo` |
| V034 | Retire a reader when the purpose graph changes. | `test_guard_round2.py::test_graph` |
| V035 | Distinguish decimal from text in bound workflow values. | `test_guard_round2.py::test_partial` |
| V036 | Retry the same approved payment after resolving a conflict. | `test_cross.py::test_conflict` `test_cross.py::test_retry` |
| V037 | Keep reviews when a vote verifier is missing. | `test_cross.py::test_missing_verifier` `test_cross.py::test_late_vote` `test_guard_round2.py::test_rotation` |
| V038 | Exclude lapsed yes votes from the deciding group. | `test_guard_round2.py::test_deciders` |
| V039 | Allow a new settlement after contradictory evidence. | `test_outcome.py::test_decide_again` |
| V040 | Hold the key while a lookup is in flight. | `test_outcome.py::test_claim` `test_late_answer.py::test_late_lookup` |
| V041 | Keep the output and reference from the same reply. | `test_outcome.py::test_separate` |
| V042 | Preserve the verdict through a failed close. | `test_outcome.py::test_close` `test_outcome.py::test_first_write` |
| V043 | Keep verifier-free reads free of invented failures. | `test_outcome.py::test_read` |
| V044 | Keep the original field report after a failed close. | `test_outcome.py::test_close` `test_outcome.py::test_lookup_close` |
| V045 | Keep disclosure evidence even on a wrong subject. | `test_outcome.py::test_wrong` |
| V046 | Serialise lookups so a fast answer cannot erase a report. | `test_core2_history.py::test_concurrent_reports` |
| V047 | Record the known disclosure after human settlement. | `test_outcome.py::test_original` |
| V048 | Refuse scalar text as a report of field names. | `test_outcome.py::test_report` |
| V049 | Warn about removing the only available lookup. | `test_outcome.py::test_removed` |
| V050 | Refuse an obsolete declaration before there can be partial progress. | `test_interface.py::test_removed_binding` |
| V051 | Distinguish human confirmation from a pending check. | `test_verdict_q2.py::test_landed` |
| V052 | Keep an unanswered verification visible after disposal. | `test_settled_disposal.py::test_closed` |
| V053 | Reject a second lifecycle story for one checkpoint. | `test_c1.py::test_false_end` `test_c1.py::test_note_beside_end` |
| V054 | Keep the payment receipt despite unsupported output. | `test_outcome.py::test_paid` |
| V055 | Show a malformed charged request as refused. | `test_guard_round2.py::test_shape` |
| V056 | Keep unknown nested keys protected and explain the refusal. | `test_cross.py::test_nested` |
| V057 | Explain a collision between withheld fields. | `test_c4.py::test_collision` |
| V058 | Allow dotted schedules with a slash. | `test_c4.py::test_shorthand` |
| V059 | Return a whole read that fits the actual frame. | `test_guard_round2.py::test_frame` |
| V060 | Reject a broker without a callable mint. | `test_guard_round2.py::test_broker` |
| V061 | Accept honestly rounded probability and score pairs. | `test_c4.py::test_rounding` |
| V062 | Accept a chosen option with positive support. | `test_c4.py::test_choice` |
| V063 | Reject invalid page classes at ingestion. | `test_c4.py::test_bad_page` |
| V064 | Keep inconclusive checks from yielding clear. | `test_c4.py::test_inconclusive` |
| V065 | Cross-run repeats are gone. Working notes still expire. | `test_memory_plane.py::test_lifetimes_can_only_be_shortened` |
| V066 | Match canonically equivalent search words. | `test_c4.py::test_accent` |
| V067 | Explain unsupported spaces in a claim ID. | `test_c4.py::test_claim` |
| V068 | Public retrieval marks a working note after the private query was removed. | `test_c4.py::test_removed` `test_retrieval_gateway.py::test_direct_query_marks_a_working_note` |
| V069 | Keep unused curation and model switches out of the interface. | `test_c4.py::test_removed` |
| V070 | Ignore a phone-only duty on an unreachable read. | `test_c4.py::test_phone` |
| V071 | Require no provider for an always denied field. | `test_c4.py::test_denied` |
| V072 | Keep retired columns out of consent and approval. | `test_c4.py::test_retired` `test_c4.py::test_packet` |
| V073 | Refuse a float cap at startup. | `test_c4.py::test_cap` |
| V074 | Allow a registered non-ASCII channel. | `test_c4.py::test_channel` |
| V075 | Distinguish withholding from usable tokens. | `test_c4.py::test_controls` |
| V076 | Describe the changed refill count. | `test_c4.py::test_refill` |
| V077 | Reject a fact age that overflows its deadline. | `test_c4.py::test_age` |
| V078 | Explain how to replace an empty menu. | `test_c4.py::test_empty` |
| V079 | Give a working remedy for a duplicate ID. | `test_c4.py::test_duplicate` |
| V080 | Reject text in a Boolean terminal flag. | `test_c1.py::test_terminal` |
| V081 | Reject missing page timestamps at ingestion. | `test_c4.py::test_bad_page` |
| V082 | Keep obsolete operation records out of the store protocol. | `test_c4.py::test_removed` |
| V083 | Keep the loan limit after two renames and rollback. | `test_release_switch.py::test_middle` |
| V084 | Allow honest new loans after old unmeasured returns. | `test_store_history.py::test_aged_return` |
| V085 | Protect an initially unscheduled checkpoint. | `test_store_history.py::test_unscheduled` |
| V086 | Allow stops during a party history scan. | `test_store_history.py::test_stop_during_scan` |
| V087 | Publish without exclusive link support. | `test_verdict_q2.py::test_linkless` |
| V088 | Preserve an incomplete package on a damaged tenant. | `test_store_restore.py::test_changed_tenant` |
| V089 | Refuse to combine evidence across a store rotation. | `test_verdict_q2.py::test_rotation` |
| V090 | Leave unrelated database permissions unchanged. | `test_store_restore.py::test_foreign` |
| V091 | Preserve orphan journals when opening a store. | `test_store_restore.py::test_orphan` |
| V092 | Mark invalid stored text unreadable. | `test_store_restore.py::test_bad_text` |
| V093 | Reject a restore missing actions or nonces. | `test_store_restore.py::test_restore_gap` |
| V094 | Observe the idle backup peer and require detection after its first read. | `test_properties_replays.py::TestBoundaries::test_backup_peer` `test_cross.py::test_restore` |
| V095 | Name the private copy left by interrupted publication. | `test_store_restore.py::test_claim` |
| V096 | Distinguish missing signals and storage failures from a verdict. | `test_verdict_q2.py::test_partial` `test_verdict_q2.py::test_closed_store` |
| V097 | Reject a repeated singular selector. | `test_verdict_q2.py::test_repeated` |
| V098 | Name the signals actually needed by a simulation. | `test_verdict_q2.py::test_partial` |
| V099 | Withhold credit when optimisation removes assertions. | `test_changes.py::test_plain_assertions` |
| V100 | Refuse placeholder signers and roles. | `test_verdict_q2.py::test_placeholder` |
| V101 | Publish one verdict after closing the factory. | `test_verdict_q2.py::test_failed_close` |
| V102 | Catch a subject query returning only its last match. | `test_conformance_store_witnesses.py::test_subject_history` |
| V103 | Catch a queue that keeps answered reviews. | `test_conformance_store_witnesses.py::test_review_history` |
| V104 | Hold the record fixed while testing another owner. | `test_conformance_adapters.py::test_existence_only` |
| V105 | Exclude private validator details from review JSON. | `test_conformance_witnesses.py::test_private_failure` |
| V106 | Detect an alias logged inside a closure. | `test_lint_source.py::test_alias_in_log` |
| V107 | Report an unreadable source folder. | `test_lint_source.py::test_lost_folder` |
| V108 | Keep unexamined notebooks open in both skills. | `test_verdict_q2.py::test_notebook` |
| V109 | Accept decimal signals in policy simulations. | `test_verdict_q2.py::test_decimal` |
| V110 | Require no positive case for a prohibited read. | `test_verdict_q2.py::test_prohibited` |
| V111 | Accept truthful statements about unknown outcomes. | `test_conformance_witnesses.py::test_unknown_statement` |
| V112 | Reject a service failure as evidence of an amount refusal. | `test_holes.py::test_wrong_payment_refusal` |
| V113 | Use a distinct second identity even on a name collision. | `test_conformance_witnesses.py::test_colleague` |
| V114 | Use a nonempty client map even when it tests false. | `test_lint_source.py::test_false_client_map` |
| V115 | Handle an external waiver path with a clear remedy. | `test_verdict_q2.py::test_external` |
| V116 | Return a decision and leave skill headings to the caller. | `test_properties_replays.py::TestBoundaries::test_skill_result` `test_verdict_sources.py::test_only_one_decision_and_reader` |
| V117 | Check saved successful adapter results. | `test_cli_gate.py::test_the_first_line_says_what_ran` |
| V118 | Explain the absent masking case in the human report. | `test_conformance_suite.py::test_a_sample_without_a_protected_field_does_not_prove_the_mask` |
| V119 | Check the entire incident response for protected content. | `test_skills_checks.py::test_reading_protected_detail_needs_a_reader_and_a_reason` |
| V120 | Exercise benefits samples with both fixed and default clocks. | `test_app_benefits_casework.py::test_every_sample_is_a_call_that_works` |
| V121 | Check production settings with a read and a refund. | `test_platform_start.py::test_a_platform_that_does_not_meet_its_profile_records_no_start` `test_platform_start.py::test_production_refuses_the_offline_judge_under_any_name` `test_platform_start.py::test_production_reads_files_again_after_conformance` |
| V122 | Detect damaged action details on retention refusal. | `test_conformance_store_witnesses.py::test_damaged_refusal` |
| V123 | Catch a lost decimal conversion after restart. | `test_package1.py::test_late_decimal_after_restart` |
| V124 | Catch blank answers without breaking the type check. | `test_conformance_witnesses.py::test_blank_answer` |
| V125 | Keep build identity stable for bound client objects. | `test_c1.py::test_client_step` `test_code_digest.py::test_client_workers` |
| V126 | Finish an approval after ten minutes with a live sign-in. | `test_wait.py::test_wait` |
| V127 | Keep the original sign-in when the test helper resumes. | `test_wait.py::test_kept` |
| V128 | Tell the caller to begin again when new work expires. | `test_keys.py::test_begin_again` |
| V129 | Accept a set of disclosed field names. | `test_outcome.py::test_report` |
| W01 | Report a pre-start outage accurately after sign-in. | `test_record_answer.py::test_outage` |
| W02 | Allow the approved action with one more entitlement. | `test_record_answer.py::test_more` |
| W03 | Match a token under narrower rights and after disposal. | `test_record_answer.py::test_token` `test_record_answer.py::test_disposed` |
| W04 | Keep status and ID visible with no calls left. | `test_record_answer.py::test_spent` |
| W05 | Show a completed refund even in an expired workflow. | `test_record_answer.py::test_peer` |
| W06 | Hide stored output after the budget or run ends. | `test_record_answer.py::test_output` |
| W07 | Keep another app’s payment out of review packets. | `test_record_answer.py::test_packet` |
| W08 | Explain how to reopen a run with different tools. | `test_core_start.py::test_wrong_owner` |
| W10 | Make an explicit close effective under a trimmed tool list. | `test_session_end.py::test_close` |
| W11 | Keep a renewed conversation live when an older pipe asks for status. | `test_session_end.py::test_overlap` |
| W12 | Keep an expired pipe closed after a clock correction. | `test_session_end.py::test_rewind` |
| W13 | Close an idle expired run after restart. | `test_session_end.py::test_idle` |
| W14 | Keep the true outcome when releases switch during payment. | `test_session_end.py::test_switch` |
| W20 | Enforce call and time limits on resume and recheck time when the store starts work. | `test_guard_admission.py::test_quota` `test_guard_admission.py::test_slow` `test_guard_admission.py::test_wait_for_store` |
| W21 | Keep a read-only step from paying through another thread. | `test_guard_admission.py::test_worker` `test_guard_admission.py::test_allowed` `test_guard_admission.py::test_late_step` |
| W22 | Allow a late approved payment but no unrelated work. | `test_guard_admission.py::test_late` |
| W30 | Escalate opposite answers in either order. | `test_delivery_decision.py::test_orders` |
| W31 | Keep a lookup answer if verification is interrupted. | `test_properties_sequences.py::TestSequences::test_crash` `test_delivery_decision.py::test_reopen` |
| W32 | Keep a definite verdict through two lost writes. | `test_delivery_decision.py::test_verdict` |
| W33 | Verify the store after a late handler reply. | `test_late_answer.py::test_late_reply` |
| W34 | Restore possible disclosure after a late yes. | `test_delivery_decision.py::test_history` |
| W35 | Invent no pending verification on a disposed read. | `test_delivery_decision.py::test_read_disposal` |
| W36 | Refuse a different reference for one delivery. | `test_scalar_controls.py::test_changed_reference` |
| W37 | Estimate disclosure from approved fields when no report arrives. | `test_delivery_decision.py::test_outbound` |
| W38 | Recover an abandoned lookup without losing the first reply. | `test_delivery_decision.py::test_abandoned_first` |
| W39 | Warn a settler about an abandoned lookup. | `test_delivery_decision.py::test_abandoned` |
| W40 | Flag changed output even after a failed check. | `test_delivery_decision.py::test_changed_output` |
| W41 | Name the action in a failed claim alert. | `test_delivery_decision.py::test_alert` |
| W42 | Name omitted declared output fields. | `test_delivery_decision.py::test_omissions` |
| W50 | Detect lost holds, stops and run ends. | `test_store_evidence.py::test_hold` `test_store_evidence.py::test_stop` `test_store_evidence.py::test_end` |
| W51 | Reject a disposed record with a missing key. | `test_store_evidence.py::test_erased` |
| W52 | Reject unreadable packets and votes. | `test_store_evidence.py::test_decisions` |
| W53 | Keep incident evidence available with a damaged final hash. | `test_store_evidence.py::test_incident` |
| W55 | Honour stops under former names from older consoles. | `test_store_switches.py::test_old_console` |
| W56 | Honour a stop under a long former name. | `test_store_switches.py::test_long_name` |
| W57 | Offer usable advice on retiring a name. | `test_store_switches.py::test_advice` |
| W60 | Count only votes live together after clock reversal. | `test_guard_time.py::test_disjoint` |
| W61 | Keep both clocks even when they initially agree. | `test_guard_time.py::test_clocks` |
| W62 | Clear an abandoned timer without charging downtime. | `test_guard_time.py::test_reopen` |
| W63 | Bind workflow identity to a captured datetime. | `test_guard_time.py::test_deadline` |
| W70 | Refuse the old keep capability before approval. | `test_memory_plane.py::test_retired_declaration` |
| W71 | Keep working notes usable after a historical refused read. | `test_note_authority.py::test_refused_source` |
| W72 | A new run cannot read a note or its metadata. | `test_memory_plane.py::test_working_notes_belong_to_one_run` |
| W73 | A caller cannot replace a hidden working note. | `test_memory_plane.py::test_one_persons_labelled_note_stays_out_of_anothers_run` |
| W75 | Keep protected claim text out of the question. | `test_review_inputs.py::test_grounding_by_key` |
| W76 | Allow record fields named instructions or criteria. | `test_model_boundary.py::test_structural` |
| W77 | Mask a name with a combining accent. | `test_unicode_copies.py::test_judge` |
| W78 | Keep the selected reader usable after retrieval. | `test_model_boundary.py::test_minimum` |
| W79 | Use the actual channel class in judgment. | `test_review_inputs.py::test_internal_channel` |
| W80 | Charge once for a valid reply subclass. | `test_model_boundary.py::test_trace` |
| W81 | Keep measured usage even on a malformed or unnamed reply. | `test_model_boundary.py::test_unnamed` `test_model_boundary.py::test_bad_reply` |
| W85 | Keep text subclasses in handler output. | `test_delivery_decision.py::test_text` |
| W86 | Refuse text where a step requires a set of tools. | `test_rules_doors.py::test_step_scalar` |
| W87 | Record a refusal for a non-text tool name. | `test_rules_doors.py::test_bad_tool` |
| W88 | Preserve a veto at a decimal boundary and reject invalid severity. | `test_review_inputs.py::test_decimal_votes` `test_review_inputs.py::test_real_severity_only` `test_review_inputs.py::test_criteria_are_owned` |
| W89 | Reject text where attestation or export requires a Boolean. | `test_rules_doors.py::test_false_attestation` `test_rules_doors.py::test_text_export` |
| W90 | Reject missing history subjects and verification anchors. | `test_rules_doors.py::test_no_subject` `test_rules_doors.py::test_no_anchor` |
| W91 | Refuse a blank app selector. | `test_rules_doors.py::test_blank_selector` |
| W92 | Check the boundaries of page numbers and decimal amounts. | `test_rules_boundaries.py::test_document_limit` `test_store_switches.py::test_large_page` |
| W93 | Preserve released fields on positional packet construction. | `test_rules_doors.py::test_board` `test_rules_doors.py::test_packet_reopened` |
| W95 | Allow a waiver for a single urgent request and record its review. | `test_individual_policy.py::test_one` |
| W96 | Accept lowercase currency menus and preserve handler spelling. | `test_individual_policy.py::test_pattern` |
| W97 | Keep worker identity stable across debug settings. | `test_rules_boundaries.py::test_workers` |
| W98 | Keep an app denial distinct from framework advice. | `test_individual_policy.py::test_rule` |
| W99 | Ignore duties made unreachable by separate denials. | `test_individual_policy.py::test_split` |
| W100 | Accept Unicode and punctuation in session resource IDs. | `test_rules_doors.py::test_bound` |
| W101 | Preserve the limit in advice on an empty resource set. | `test_rules_doors.py::test_empty_bound` |
| W102 | Explain invalid fallback terms and support callable proxies. | `test_rules_boundaries.py::test_region` `test_rules_boundaries.py::test_proxy` `test_rules_boundaries.py::test_retired` `test_rules_doors.py::test_old_key` |
| W105 | Reject incomplete prescription flags. | `test_example_records.py::test_bad_order` |
| W106 | Keep late callbacks from clearing another account. | `test_example_records.py::test_late_callback` |
| W107 | Reject rounded or excessive starter refunds. | `test_example_records.py::test_overpaid` `test_example_records.py::test_final_cent` |
| W108 | Check consent by instant in the repeated hour. | `test_example_records.py::test_repeated_hour` |
| W110 | Keep helper sign-ins explicit and reject incomplete study controls. | `test_example_records.py::test_clinic_voter` `test_conformance_steps.py::test_no_page_from_a_broken_start` `test_app_starters.py::test_no_refund_key` |
| W111 | Match release advice to the conditions actually checked. | `test_cli_gate.py::test_not_here_closes_a_condition` `test_profile_healthcare.py::test_an_emergency_opens_part2_for_treatment_only` `test_guard_run.py::test_catching_an_uncertain_outcome_still_blocks_completion` |
| W112 | Allow a permitted request with mandatory facts through the emergency probe. | `test_scalar_controls.py::test_emergency` |
| W113 | Catch an adapter that ignores the refund customer. | `test_proofs_probes.py::test_wrong_owner` |
| W114 | Exercise store methods and detect broken implementations. | `test_proofs_store.py::test_every_method` `test_proofs_store.py::test_broken` |
| W115 | Keep lint open on a single unread notebook. | `test_proofs_doors.py::test_named_file` |
| W116 | Block undecided signers. | `test_proofs_doors.py::test_unanswered` |
| W117 | Explain the difference between changed and repeated requests. | `test_proofs_probes.py::test_changed_key` |
| W118 | Catch missing reviewer tenant and sign-in checks. | `test_proofs_probes.py::test_vote_rule` |
| W119 | Require a new connection to claim that data survived closing. | `test_proofs_store.py::test_reused` `test_proofs_store.py::test_failed_close` |
| X01 | Keep possible exposure visible when delivery becomes uncertain. | `test_delivery_decision.py::test_history` |
| X02 | Retry only the lost save on the initial or lookup close. | `test_outcome.py::test_lookup_close` `test_outcome.py::test_close` |
| N1 | Hold the key after an abandoned lookup contradicts its successor. | `test_properties_sequences.py::TestSequences::test_late` |
| N2 | Enforce one call across SDK, tool and direct guard routes. | `test_properties_sequences.py::TestSequences::test_budget` |
| N3 | Accept an enum string ID at sign-in. | `test_properties_replays.py::TestText::test_N3_sign_in` `test_properties_replays.py::TestText::test_plain` `test_properties_replays.py::TestText::test_refusals` |
| N4 | Accept enum string names and values in previews. | `test_properties_replays.py::TestText::test_N4_preview_name` `test_properties_replays.py::TestText::test_N4_preview_value` `test_properties_replays.py::TestText::test_plain` `test_properties_replays.py::TestText::test_refusals` |
| N5 | Keep text subclasses in replies without charging for fallback. | `test_model_boundary.py::test_trace` |
| N6 | Accept enum strings in judge model, choice and wire option names. | `test_properties_replays.py::TestText::test_N6_model` `test_properties_replays.py::TestText::test_N6_choice` `test_properties_replays.py::TestText::test_N6_option` `test_properties_replays.py::TestText::test_plain` `test_properties_replays.py::TestText::test_refusals` |
| D1 | Refuse nested runs, MCP sessions and workflows. Helpers may still read. | `test_case_close.py::test_nested_begin` `test_case_close.py::test_nested_workflow` `test_workflow_place.py::test_nested` |
| D2 | Give a kind one number form at build and across starts. | `test_case_close.py::test_app_form` `test_case_close.py::test_saved_form` |
| D3 | Return a corrected letter to review under the same id. | `test_case_close.py::test_letter` |
| D4 | Give a colleague the same private answer for every guess after a no. | `test_case_close.py::test_private_no` |
| D5 | Allow the next step to read, tell and ask. Hold conflicting effects and completion. Show open work on entry. | `test_case_close.py::test_tell` `test_case_close.py::test_ask` `test_case_close.py::test_conflict` `test_case_close.py::test_earlier` |
| D6 | Check the run clock on direct note writes by a parent or helper. | `test_case_close.py::test_note_time` `test_case_close.py::test_note_step` `test_case_close.py::test_note` |
| D7 | Show the age of a refusal older than 30 days. | `test_case_close.py::test_age` |
