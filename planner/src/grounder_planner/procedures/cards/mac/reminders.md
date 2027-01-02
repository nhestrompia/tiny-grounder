# Reminders card
- Pick the list in the sidebar first when the goal names one.
- Add: click the list's add control; next_call then lists the title, notes and date fields. Type the ones the goal
  needs with replace=true in one batch (the title takes no submit), then commit with CMD+ENTER as next_call says.
- Due date: type the date field as YYYY-MM-DD with submit=true; work out relative days from today's date.
- Notes text goes in the notes field under the title, or through Edit Details (the info button).
- Priority or flag: context_menu_pick(ref=<reminder row>, item="Priority", option="High") (Low, Medium, None).
- Traps: a listing bumps the revision, so refs read before it are stale; re-read them. Fill only placeholders you need.
- Check: find(text=<title>) shows the reminder row; a property shows in the readback of select_option.
