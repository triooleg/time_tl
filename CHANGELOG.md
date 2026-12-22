# Changelog

Time TL records user-visible changes and fixes by package version. The
[operations timeline](docs/operations/TIMELINE.md) records build identities,
deployments and their verification.

## Unreleased

## 0.2.5.post20

- Count enabled electricity notifications separately from missing address confirmations.
- Version admin scripts and styles by content so updated counters and the school directory
  work after a normal page reload.

## 0.2.5.post19

- Split Telegram accounts and schedules, and show subscription counts by service.
- Record recent private interactions and explicit membership changes from rollout onward.
- Show linked school account names from the authenticated journal in a separate owner-only
  list. Keep names in encrypted school snapshots and remove them on unlink.

## 0.2.5.post18

- Record explicit private-chat blocks and deactivated users as one failed dispatch.
  Ship the paired monitor update to isolate these refusals without stopping unrelated
  services. Unknown delivery outcomes still require protected recovery and never replay.
  The production controller retains its two-minute restart delay.

## 0.2.5.post17

- Enable homework, changes, unfinished tasks at 18:00 Kyiv time, grades, absences and teacher
  messages on first successful school sync. Preserve prior choices when refreshing credentials.
- Explain notification defaults before linking and in Ukrainian help.
- After more than 90 days without journal updates, refresh history before announcing changes.

## 0.2.5.post16

- Add Ukrainian step-by-step help cards with examples and shortcuts for enabled services.
- Show the teacher and subject in school feedback and history. Read the subject below the name
  in the diary, falling back to a unique timetable match without replaying older notes.

## 0.2.5.post15

- Skip a daily summary if its territory record disappears before the final delivery check.

- Refresh and retain every published DTEK Dnipro schedule every five minutes, even without subscribers. Keep other operators scoped to demand.
- Guide DTEK users through address lookup only. When the directory has no confirmed line, keep the street for another attempt and leave the current subscription unchanged.

## 0.2.5.post14

- Use the active alerts.in.ua territory catalogue for both power address lookup paths. Preserve the confirmed alert region.

## 0.2.5.post13

- Pause lesson, return-to-lesson and homework notifications during confirmed school holidays.

- Collect all Alerts Energy region pages under the shared request budget.
- Confirm DTEK lines by settlement, street and house. Keep only the confirmed queue and revision in the subscription.
- Support DTEK queues 1.1 through 18.1 for local schedules and reminders. Require a new address confirmation for legacy subscriptions.
- Require signed address capability and scoped credentials before enabling the wizard.

## 0.2.5.post12

- Resume teacher polling after restart and opt-in. Keep DTEK house schedules separate from group lookup.
- Add private, newest-first history for up to 100 teacher notes from the current diary page. Retry transient feedback polling failures without re-authentication or replay.
- Match due lists and counts to the school deadline. Keep tasks with no deadline in their own lesson-date view.
- Preserve local completion flags and suppress spurious changes from previously included undated keys.
- Refresh Telegram cards, school navigation, button hierarchy and the compact My Day timeline.

## 0.2.5.post11

- Show semester results by subject and the student's comparison-page average with independent periods.
- Check teacher feedback every minute during an active opted-in school session, including notes without a lesson date.
- Separate homework without a deadline from tomorrow's due count in My Day.
- Render section signs in homework, My Day and reminders without changing completion or delivery keys.

## 0.2.5.post10

- Fix homework delivery in the sender using the verified release flag and school configuration.
- Send tomorrow’s checklist after class, then only changes. Remind about unfinished work at 18:00 Kyiv time or a user-selected time.
- Add separate opt-in for new grades, absences and lesson feedback. Include the assessment type when verified and the lesson topic when available.
- Show unfinished tasks for tomorrow directly below the schedule in the private My Day view.
- Add Ukrainian school settings and a browser button for copying the one-time confirmation code.
- Import dated lessons only without an active timetable. Preserve manual edits and pending reminders, and reject obsolete plans before they can reserve an event key.

## 0.2.5.post9

- Fix the empty school package initializer rejected during runtime integrity verification.
- Today’s list and opt-in after-class summaries with subsequent changes through the shared outbox.
- Direct school login form access and a monthly homework picker. The selected
  date stays fixed while paging, refreshing and marking work complete.

## 0.2.5.post8 — candidate

- Optional «Моя школа» student connection, tomorrow's timetable and homework,
  local completion tracking and 30-minute sync. See [setup](docs/MOIA-SHKOLA.md).

## 0.2.5.post7 — 2026-12-06

- Accept the optional numeric threat identifier supplied by alerts.in.ua while
  retaining validation of threat fields and snapshot freshness.
- Direct DTEK Dnipro customers to the operator's address lookup. Pause queue-based
  schedules, PNG cards and notifications for this operator while address-only
  schedules are in effect.

## 0.2.5.post6 — 2026-11-26

- Add PNG weather cards with four time periods and an hourly forecast using cached data.
- Keep optional humidity, wind direction, pressure and clear-sky UV alongside the existing forecast without changing collection intervals or notification rules.

## 0.2.5.post5 — 2026-11-26

- Export the fresh daily outage schedule as a PNG in Telegram. The bot creates the image in memory from cached data and leaves the photo in the chat.

## 0.2.5.post4 — 2026-11-26

- Keep freshly published outage hours visible in Telegram when the API also reports local restrictions. The card marks the published hours as a reference and the notification rules remain unchanged.

## 0.2.5.post3 — 2026-11-25

- Notify opted-in users when the cached outage schedule status changes for their operator, group and day.
- Show the published schedule for the requested day when the provider omits its publication timestamp and the cache was checked recently.

## 0.2.5.post2

- Show the alerts.in.ua level on alert-start messages when the provider supplies a recognized level.

## 0.2.5.post1 — 2026-11-12

- Notify opted-in users when fresh cached Alerts Energy data shows emergency
  restrictions starting or a valid schedule returning for their operator and group.

## 0.2.5 - 2026-11-07

- Keep weather notification bodies compact and source-free; preserve the
  existing source/licence view and 07:00, 12:00 and 18:00 bulletin schedule.
- Show an observed, approximate duration on each confirmed all-clear, with an
  explicit missing-history label when a trustworthy duration is unavailable.
- Remove shelter instructions from alert-start and all-clear notification text.
- Add consent-bound reports around 22:00 for the previous local 22:00-to-22:00
  period: new alerts, observed total duration, carryover and incomplete history.
- Persist aggregate alert history in migration 0015 and retain delivery
  tombstones across territory changes. Report/history processing is disabled
  by default until the signed production release enables it.
- Validate encrypted backup restores for schema 0015 without changing retained
  backup keys, encryption format or earlier schema inspectors.

## 0.2.4 - 2026-11-06

- Show the Kyiv date next to the start time in the My Day summary.

## 0.2.3 - 2026-11-06

- Compact Telegram weather cards with rounded temperatures, local precipitation times,
  significant wind gusts, and brief recommendations.
- Bind scheduled lesson reminders to the confirmed alert territory in combined mode.
- Retain the full operator schedule needed to validate opted-in electricity reminders.
- Send opted-in weather bulletins at 07:00, 12:00, and 18:00 Kyiv time.

## 0.2.2 - 2026-11-05

- Explain the enabled bot features in the Ukrainian Help menu.

## 0.2.1 - 2026-11-05

- Show temperatures and expected precipitation for night, morning, midday and evening in Telegram weather forecasts.

## 0.2.0 — 2026-11-05

### Included features

- Telegram includes the day view, lesson schedules, homework and calendars.
- Electricity schedules use a shared Alerts Energy API cache. Weather forecasts
  use a shared PostgreSQL cache for the user's selected locality.
- Weather cards show precipitation by date and distinguish the current
  temperature from the daily range. Weather settings show individual
  notification types and local time.

### Changes

- Bind queued alert, all-clear and return-to-lesson messages to the verified
  alert transition so recovery or a later transition cannot revive an old
  notification.
- Distinguish expected cancellations from delivery failures. The new monitor
  records the first HOLD reason and which services were confirmed stopped.
- Show active electricity, weather and calendar notifications in the Telegram
  home menu.
- Add opt-in reminders 10 minutes before timed events in personal calendars.
  Calendar reminders require a signed capability on the bot, planner and sender.
- Add migrations for alert transition binding and calendar consent. Verify both
  additions during backup restoration.

## 0.1.0

- Initial package version. Included the local schedule engine, official-alert
  integration, Telegram menus, PostgreSQL persistence and outbox, background
  workers, and the owner dashboard.
