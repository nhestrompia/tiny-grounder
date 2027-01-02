#!/bin/zsh
# warmup.sh TASK OUTDIR: open the app a macOS task's setup scripts (cold Notes/Calendar/Reminders/System Settings
# time out on their first osascript) and wait up to 30 s for it to answer. Logs to OUTDIR/warmup.log.
TASK=$1; OUT=$2; ROOT=${0:A:h:h:h}
case $TASK in notes-*) APP=Notes;; calendar-*) APP=Calendar;; reminder*) APP=Reminders;;
              settings-*|systemsettings-*) APP="System Settings";; *) exit 0;; esac
mkdir -p $OUT; W0=$(date +%s); SSH=$ROOT/demo/macapps/vmssh.sh
$SSH exec open -a "$APP" >/dev/null 2>&1
for i in {1..30}; do $SSH exec osascript -e "tell application \"$APP\" to name" >/dev/null 2>&1 && break; sleep 1; done
echo "warmup $APP $(( $(date +%s) - W0 ))s ok=$([[ $i -lt 30 ]] && echo 1 || echo 0)" >> $OUT/warmup.log
