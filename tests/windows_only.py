"""The tests that can only pass on Windows, each with the reason. ``conftest.py`` skips them elsewhere; on Windows they
all run. (Tests that need a real part of the PC, such as Office, carry their own marks.)

They hold the Windows app to Windows: none of what they test is in the Mac app, which has its own tests
(``test_mac_*.py``). ``test_windows_only.py`` keeps this list true: every test named here exists.
"""
from __future__ import annotations

_FOLDERS = "Windows' protected folders (C:\\Windows, AppData, another user's profile) and the rules for them"
_PATHS = "paths written the Windows way, with backslashes and no difference between capital and small letters"
_DOCUMENTS = "Word documents of the Windows skills, whose places are kept as Windows paths"
_PROFILE = "Windows' profile folders (%APPDATA%, %LOCALAPPDATA%); test_mac_migration.py has the Mac's"
_USER32 = "Windows' own functions (user32, shell32) and their data"
_PAINT = "drives Paint through UI Automation"
_OCR = "Windows' text recognition"
_SHELLS = "PowerShell, cmd and the names of Windows' own programs"
_CLI = "command-line apps run in Windows Job Objects"
_TIMING = "the Windows conversation reading the Windows screen while it works; its timing is made for Windows' clock"
_CALENDARS = "reads a calendar through UI Automation; its waits are made for Windows' clock"
_EXPLORER = "opens a folder in Windows File Explorer, with Windows' paths and its rules for what a row opens"
_FONTS = "the layout of the Windows windows, measured in Windows' fonts"
_POSTER = "words drawn into a slide's picture, for PowerPoint: what fits, and which letters have a font, as Windows has it"
_OPEN_FILES = "asks through COM which files Word, Excel and PowerPoint have open"
_OUTLOOK = "Outlook's object model, through COM"

WINDOWS_ONLY: dict[str, dict[str, str]] = {
    "test_articles_to_docs.py": dict.fromkeys((
        "test_a_failure_part_way_keeps_what_was_made_and_the_retry_finishes", "test_a_retry_makes_no_second_copy",
        "test_continue_makes_only_the_missing_ones_where_the_others_are",
        "test_five_documents_ask_once_where_then_are_made_saved_and_read_back",
        "test_the_same_title_twice_is_two_files_and_never_replaces_the_earlier_document"), _DOCUMENTS),
    "test_audit2_office.py": dict.fromkeys((
        "test_h18_files_in_protected_folders_ask_first_and_ordinary_files_do_not",
        "test_h18_saving_into_key_folders_or_appdata_is_not_silent",
        "test_h20_downloaded_files_open_in_protected_view",
        "test_h20_without_protected_view_a_downloaded_file_is_not_opened"), _FOLDERS),
    "test_audit2_safety.py": {"test_shells_and_tools_by_their_friendly_names_ask": _SHELLS},
    "test_audit2_skills.py": dict.fromkeys((
        "test_a_redirected_known_folder_on_a_share_is_allowed", "test_cwd_is_checked", "test_normal_paths_keep_working",
        "test_runnable_files_shells_power_and_protected_areas_are_never_skippable",
        "test_voxlings_own_settings_and_data_are_never_touched",
        "test_with_voxling_home_only_its_settings_and_data_are_guarded"), _FOLDERS),
    "test_audit3_mediums.py": {"test_open_with_never_starts_the_app_in_the_file_s_folder": _USER32},
    "test_audit3_security.py": {
        "test_office_reads_from_protected_folders_ask_with_a_kind_that_is_never_skipped": _FOLDERS,
        "test_quiet_mode_asks_before_reading_secrets": _SHELLS,
        "test_unzip_from_a_protected_folder_asks_and_is_never_skipped": _FOLDERS},
    "test_calendar_change.py": {"test_outlook_deletes_through_its_object_model_after_one_question": _OUTLOOK},
    "test_calendar_check.py": {"test_after_save_the_event_is_looked_up_on_its_day_and_hour": _CALENDARS},
    "test_chart_count_layout_save.py": {
        "test_save_it_and_attach_it_to_an_outlook_email_is_one_job": _OPEN_FILES},
    "test_command_results.py": dict.fromkeys((
        "test_a_check_must_only_read", "test_anything_else_is_not_counted_as_only_reading"), _SHELLS),
    "test_connections_audit.py": dict.fromkeys((
        "test_an_assistant_is_never_run_without_what_keeps_it_to_reading",
        "test_an_older_claude_loses_only_the_option_it_does_not_know", "test_an_older_cursor_agent_keeps_its_ask_mode"),
        _CLI),
    "test_connections_ui.py": dict.fromkeys((
        "test_add_a_command_line_app_test_it_save_it_and_try_it", "test_detect_reads_the_help_after_a_yes",
        "test_turn_on_sign_in_and_try_it"), _CLI),
    "test_deck_pictures.py": {"test_too_many_words_for_a_picture_are_refused_before_powerpoint_is_touched": _POSTER},
    "test_docs_speed.py": {"test_a_summary_is_kept_with_its_document_until_the_document_changes": _PATHS},
    "test_docs_speed_review.py": dict.fromkeys((
        "test_a_document_that_was_not_written_again_keeps_the_summary_it_holds",
        "test_the_one_still_missing_of_several_is_a_file_like_the_others"), _DOCUMENTS),
    "test_end_state.py": {"test_a_second_sentence_that_joined_the_job_is_compared_too": _TIMING},
    "test_files_find_fast.py": {
        "test_index_hits_the_walk_would_refuse_are_dropped": _FOLDERS,
        "test_known_folder_scan_keeps_the_safety_rules": _FOLDERS,
        "test_query_is_none_when_the_index_cannot_answer": "Windows Search"},
    "test_first_minutes.py": dict.fromkeys((
        "test_a_running_job_never_pushes_the_box_or_stop_off_a_low_screen",
        "test_the_result_is_in_view_when_the_job_ends"), _FONTS),
    "test_gmail_body_replace.py": {
        "test_reading_a_file_voxling_made_or_one_that_is_not_there_asks_nothing": _FOLDERS},
    "test_gpu_capture.py": {"test_the_worker_takes_the_pixels_and_reads_the_controls_meanwhile": _TIMING},
    "test_install_flow.py": dict.fromkeys((
        "test_after_an_install_voxling_takes_the_new_path_and_tells_every_window",
        "test_the_path_is_read_from_the_registry_user_and_machine"), "the PATH in Windows' registry"),
    "test_installs.py": {"test_find_program_finds_a_real_one": _SHELLS},
    "test_job_chains.py": dict.fromkeys((
        "test_mail_with_files_finds_the_files_and_drafts_one_gmail_email",
        "test_mail_with_files_goes_to_outlook_on_this_pc_unless_on_the_web", "test_mail_with_files_never_sends",
        "test_mail_with_files_passes_an_unsaved_document_to_the_mail_skill_which_saves_it_first",
        "test_mail_with_files_passes_on_a_failed_attachment_with_the_draft_still_open",
        "test_mail_with_files_stops_when_the_user_declines_the_draft"), _OPEN_FILES),
    "test_live_job_reliability.py": {
        "test_a_file_in_a_profile_that_does_not_exist_says_how_to_name_the_users_own_folder": _FOLDERS},
    "test_live_screen.py": dict.fromkeys((
        "test_a_backend_without_context_gets_no_summary_and_no_extra_reads",
        "test_the_table_is_reused_while_the_screen_is_still_and_read_again_after_acting_or_a_change"), _TIMING),
    "test_live_tell_the_end.py": {
        "test_a_confirm_call_answered_with_silence_is_told_all_the_same": _TIMING},
    "test_live_tools.py": {"test_act_reobserves_after_a_screen_change": _TIMING},
    "test_one_each.py": {"test_a_combined_document_that_is_there_stays_and_is_told": _DOCUMENTS},
    "test_packaging.py": {
        "test_comtypes_code_is_generated_in_local_app_data": "comtypes, which only Windows has",
        "test_doctor_camera_line_opens_no_camera": "the Windows self-check; the Mac app has its own"},
    "test_open_folder_proof.py": {"test_the_spelling_of_the_folder_does_not_matter": _PATHS},
    "test_poster.py": dict.fromkeys((
        "test_a_long_title_gets_smaller_letters_then_the_whole_slide_and_too_many_words_are_refused",
        "test_letters_no_font_has_are_refused_and_never_drawn_as_boxes"), _POSTER),
    "test_real_check_screen_steps.py": dict.fromkeys((
        "test_a_folder_whose_title_comes_late_is_seen_to_be_open", "test_opening_a_folder_that_was_named_asks_nothing"), _EXPLORER),
    "test_rename_voxling.py": dict.fromkeys((
        "test_a_vayke_profile_moves_to_voxling_on_first_start", "test_an_amrak_profile_moves_too",
        "test_an_old_folder_that_comes_back_is_not_merged_again", "test_both_folders_merge_without_losing_anything",
        "test_removing_user_data_takes_the_old_folders_too",
        "test_vayke_wins_over_an_older_amrak_folder_which_is_left_alone"), _PROFILE),
    "test_safety_gate_fixes.py": {"test_a_different_program_first_on_path_asks_again": "programs found by .exe on the PATH"},
    "test_save_place.py": {"test_the_runner_refuses_a_system_folder": _FOLDERS},
    "test_save_place_ui.py": {"test_the_receipt_offers_to_open_the_folder_of_a_saved_file": _PATHS},
    "test_screen_worker.py": {"test_screen_job_is_refused_in_show_me_how_and_can_be_stopped": _TIMING},
    "test_skill_summaries.py": {
        "test_a_name_open_in_excel_is_read_from_excel_never_from_word": _OPEN_FILES,
        "test_continue_after_the_documents_makes_nothing_twice": _DOCUMENTS},
    "test_skills_apps.py": {"test_skills_are_registered_in_the_apps_group": "installing programs with winget"},
    "test_skills_clipboard.py": dict.fromkeys((
        "test_screenshot_refuses_protected_paths_when_run", "test_screenshot_risk"), _FOLDERS),
    "test_skills_files.py": {
        **dict.fromkeys((
            "test_areas", "test_delete_refuses_protected_places_even_when_run_directly", "test_find_by_name_and_text",
            "test_listing_protected_areas_asks_first", "test_write_refuses_protected_places_even_when_run_directly",
            "test_writes_into_protected_areas_are_denied"), _FOLDERS),
        **dict.fromkeys((
            "test_a_bare_file_name_is_found_on_the_desktop_or_in_downloads", "test_copy_files_and_folders",
            "test_create_folder", "test_rename", "test_write_creates_and_protects_existing_files"), _PATHS)},
    "test_skills_office.py": {
        "test_private_mode_never_uses_outlook": _OUTLOOK, "test_save_as_xlsx_csv_pdf_and_in_place": _PATHS,
        "test_save_risks": _FOLDERS},
    "test_teams_add_guest.py": {"test_keys_go_only_to_the_control_that_has_the_focus": _USER32},
    "test_teams_calendar.py": {"test_a_slow_teams_still_answers_in_time": _CALENDARS},
    "test_teams_calendar_review.py": {
        "test_a_new_event_that_shows_behind_another_one_after_the_turn_is_found_in_the_first_look": _CALENDARS},
    "test_teams_calendar_second.py": dict.fromkeys((
        "test_a_look_that_ran_out_of_time_says_so_also_when_it_put_the_view_back",
        "test_on_a_calendar_slower_than_a_move_may_take_the_look_ends_on_the_asked_week"), _CALENDARS),
    "test_ui_shell.py": {"test_test_voice_uses_the_chosen_engine": "Windows' own voices"},
    "test_verified_skills.py": {"test_the_other_file_changes_read_themselves_back": _PATHS},
    "test_web_links.py": {
        "test_one_document_of_six_says_six_asked_one_made_and_the_rest_completes_it": _DOCUMENTS},
    "test_win_input.py": dict.fromkeys((
        "test_password_box_check_works_without_the_ptr_export_on_32_bit_python", "test_tag_and_struct_layout"), _USER32),
    "test_win_ocr.py": dict.fromkeys((
        "test_a_big_picture_is_capped_at_what_windows_accepts", "test_languages_are_tried_in_order_and_matched_by_language",
        "test_recognize_enlarges_a_small_picture_and_maps_boxes_back", "test_recognize_takes_png_and_jpeg_bytes"), _OCR),
    "test_win_paint.py": dict.fromkeys((
        "test_a_blank_canvas_is_resized_to_the_picture_and_drawn_on",
        "test_a_missing_ribbon_control_is_reported_for_the_fallback",
        "test_a_picture_already_in_paint_gets_the_drawing_fitted_inside_it", "test_a_stop_before_drawing_draws_nothing",
        "test_a_stop_while_paint_is_being_set_up_goes_no_further",
        "test_a_stop_while_paint_starts_stops_waiting_for_it", "test_no_classic_paint_is_reported_for_the_fallback",
        "test_run_live_stops_and_says_so_when_the_user_takes_over"), _PAINT),
    "test_win_shell.py": dict.fromkeys((
        "test_app_index_scans_once_off_thread_and_caches", "test_app_index_survives_a_failing_source",
        "test_open_maps_launch_failures"), _USER32),
    "test_win_uia.py": {"test_win32_helpers_work_without_the_ptr_export_on_32_bit_python": _USER32},
}


def windows_only(file: str, test: str) -> str:
    """Why this test runs on Windows only, or an empty string."""
    return WINDOWS_ONLY.get(file, {}).get(test, "")
