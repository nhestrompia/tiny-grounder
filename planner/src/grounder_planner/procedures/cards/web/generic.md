# Web card
- Start with snapshot; prefer visible links and controls over guessed URLs.
- find(text) greps controls, navigation and rows; follow its next_call.
- Lists and tables: read_rows (or read_rows_answer) on the collection; scope="traverse" when coverage is incomplete;
  sort plus limit for top or bottom N; where for a filter; count instead of reading every row.
- Forms: type with replace=true per field, select_option for menus, then click the submit control.
- Show/open/view goals: being on the page is the result; finish as a navigation outcome.
- Finish with done: {"answered": value}, or {"completed": true}, {"blocked": reason}, {"not_found": reason}.
- Check: after an action, the receipt's state, URL or a find shows the result before calling done.
