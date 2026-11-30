# Tool permission inventory

The workflow authorizes the batch before running calls in separate LangGraph tasks. Consecutive calls marked parallel-safe may run together.
Completed calls are reused on resume. Unknown tools default to dangerous and use the same isolated execution path.
Capabilities never imply safety; contradictory safe/mutating registrations are rejected.
File copies authorize paths during preparation and read the payload during execution.

| Tool | Risk | Permission preparation | Business interrupt |
|---|---|---|---|
| ask_user | safe | Shared descriptor authorization | True |
| bash | mutating | CodingService.prepare_batch | False |
| browser_close | mutating | Tool-specific preparation and execution recheck | False |
| browser_handoff | mutating | Tool-specific preparation and execution recheck | True |
| browser_run | mutating | Tool-specific preparation and execution recheck | False |
| browser_screenshot | safe | Tool-specific preparation and execution recheck | False |
| browser_snapshot | safe | Tool-specific preparation and execution recheck | False |
| calendar_check_availability | safe | Shared descriptor authorization | False |
| calendar_create_event | mutating | Shared descriptor authorization | False |
| calendar_delete_event | mutating | Shared descriptor authorization | False |
| calendar_get_agenda | safe | Shared descriptor authorization | False |
| calendar_get_event | safe | Shared descriptor authorization | False |
| calendar_list_calendars | safe | Shared descriptor authorization | False |
| calendar_list_events | safe | Shared descriptor authorization | False |
| calendar_update_event | mutating | Shared descriptor authorization | False |
| computer_action | mutating | Tool-specific preparation and execution recheck | False |
| computer_screenshot | safe | Tool-specific preparation and execution recheck | False |
| copy_files | mutating | Tool-specific preparation and execution recheck | False |
| delegate_task | mutating | Shared descriptor authorization | False |
| delete_scheduled_task | mutating | Shared descriptor authorization | False |
| edit | mutating | CodingService.prepare_batch | False |
| generate_image | mutating | Shared descriptor authorization | False |
| get_current_time | safe | Shared descriptor authorization | False |
| glob | safe | CodingService.prepare_batch | False |
| grep | safe | CodingService.prepare_batch | False |
| html_preview | mutating | Shared descriptor authorization | False |
| instabox_machine_create | dangerous | Tool-specific preparation and execution recheck | False |
| instabox_machine_delete | dangerous | Tool-specific preparation and execution recheck | False |
| instabox_machine_fork | dangerous | Tool-specific preparation and execution recheck | False |
| instabox_machine_get | safe | Tool-specific preparation and execution recheck | False |
| instabox_machine_list | safe | Tool-specific preparation and execution recheck | False |
| instabox_machine_resume | mutating | Tool-specific preparation and execution recheck | False |
| instabox_machine_start | mutating | Tool-specific preparation and execution recheck | False |
| instabox_machine_stop | mutating | Tool-specific preparation and execution recheck | False |
| instabox_machine_suspend | mutating | Tool-specific preparation and execution recheck | False |
| instabox_port_close | mutating | Tool-specific preparation and execution recheck | False |
| instabox_port_list | safe | Tool-specific preparation and execution recheck | False |
| instabox_port_publish | mutating | Tool-specific preparation and execution recheck | False |
| instabox_port_rotate_token | mutating | Tool-specific preparation and execution recheck | False |
| instabox_port_set_access | mutating | Tool-specific preparation and execution recheck | False |
| instabox_snapshot_create | mutating | Tool-specific preparation and execution recheck | False |
| instabox_snapshot_delete | dangerous | Tool-specific preparation and execution recheck | False |
| instabox_snapshot_get | safe | Tool-specific preparation and execution recheck | False |
| instabox_snapshot_list | safe | Tool-specific preparation and execution recheck | False |
| instabox_snapshot_restore | dangerous | Tool-specific preparation and execution recheck | False |
| list_dir | safe | CodingService.prepare_batch | False |
| list_scheduled_tasks | safe | Shared descriptor authorization | False |
| read | safe | CodingService.prepare_batch | False |
| read_process_output | safe | CodingService.prepare_batch | False |
| request_plan_review | safe | Shared descriptor authorization | True |
| schedule_task | mutating | Shared descriptor authorization | False |
| skill | mutating | Shared descriptor authorization | False |
| stop_process | mutating | CodingService.prepare_batch | False |
| web_fetch | safe | Shared descriptor authorization | False |
| web_search | safe | Shared descriptor authorization | False |
| write | mutating | CodingService.prepare_batch | False |
| write_process_input | mutating | CodingService.prepare_batch | False |
| write_todos | mutating | Shared descriptor authorization | False |

Detailed actions are classified by ACTION_RISK; shell uses classify_command. MCP readOnlyHint=true is safe, otherwise dangerous.
Computer open_url/type_secret and public Instabox ports add dangerous operations. Snapshot restore always confirms outside full_access.
Browser handoff has its own persisted invocation state as well as the per-call task checkpoint.
