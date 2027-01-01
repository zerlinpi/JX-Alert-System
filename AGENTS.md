# JX-Alert-System development agreement

- Check the local work, the GitHub state, and the server revision before
  continuing. Preserve user changes when combining updates.
- Owner decision (Nov 2026): the repository keeps a single branch, `main`. Commit
  each tested update on top of `main` and push it to `zerlinpi/JX-Alert-System`
  as a fast-forward; do not leave other branches on GitHub, locally or on the
  server. Never force-push or rewrite `main`. When the owner asks to keep work
  local, say in the report that it is not pushed.
- Deploy only an identified, tested commit of `main` (or a git bundle of it when
  the work is local). Verify the commit's tree on the server, and use
  `deploy/upgrade.sh` / `deploy/rollback.sh` (backup, checks, rollback path).
- Report the exact revision/tree tested, actual test results, deployed revision,
  unresolved issues, and rollback path. Never claim unexecuted tests or deployment.
- Preserve `.env`, credentials, historical data, and Docker data volumes. Never
  print or commit secrets. Keep credentials in private 0600 files, separate from code.
- SparkX MCP is the only business data source. Scheduled lanes, console previews
  and test sends only read: offer them only the tools in `sparkx.client.READ_TOOLS`
  that SparkX also marks `readOnlyHint=true`. Do not add other data sources,
  collectors or their credentials.
- Owner decision (Jan 2027, per-person and per-store access): ads may be changed
  only through the Feishu bot's write mode, when the console's 「广告写入」 switch
  (`data/sparkx-write.json`, off by default and off when unreadable) is on.
  Check the sender's grants for every targeted SparkX profile. A saved empty
  grant map denies all writers, including leads. Keep the old lead-only policy
  only for already-enabled v1 installations before their first grant save.
  Only eligible senders get applicable write tools and Skills. The worker, never the
  model, decides the turn: a plan turn blocks every write call; writes run only in
  the turn where the same authorized sender, in the same conversation, answered exactly
  「确认执行」 to that plan (at most 30 minutes old), at most `agent.MAX_WRITES`
  calls, and an interrupted execute turn is never run again. Every attempt is kept
  as a `sparkx_write` row without the confirmToken. SparkX's skill-platform tools
  are never offered. Never call a write tool against live SparkX in development or
  tests (use fakes).
- Owner decision (Nov 2026): DeepSeek queries SparkX itself, as an MCP agent, like
  WorkBuddy/Claude with SparkX. Pass the tools exactly as SparkX lists them and the
  results unmodified (only an over-long result is cut, with a note). Install the
  official Skills from SparkXAI/SparkXAI-MCP into `data/` (never into this
  repository) and let DeepSeek read them through `read_skill`: every read Skill and
  every write Skill whose tools this release knows (a Skill needing any other tool
  is listed with the reason, never installed). The owner ticks in the console which
  optional read Skills DeepSeek uses (the required query Skills always stay on);
  write Skills cannot be ticked one by one and are offered only in write mode; a
  run offers only the Skills whose tools SparkX offers this token.
- Sync the official SparkX Skills catalog on scheduler startup, hourly and on visiting
  the SparkX console page. Publish complete catalogs from the verified upstream
  commit. Preserve the last usable catalog and the owner's choices across updates.
- The system fixes each lane's scope (completed dates, monitored stores) and output
  contract around the owner's editable task text. Hourly findings must name a
  campaign ID that SparkX returned and satisfy the owner's thresholds, or they are
  dropped; each campaign/category is alerted once per marketplace day. Missing data
  stays missing, never zero. The system, not the model, settles the daily report
  (`reports/coverage.py`, `reports/figures.py`): no overview before the first
  section, the store table led by 广告花费, ACOS, TACOS, CPC, ROAS, CVR (owner, Nov
  26 2026), nothing under it but the system's line of stores that spent the day
  before and nothing on the day (from that run's SparkX rows), no 须知 sentence
  without information, and every 环比 checked against its row.
- The Feishu bot chats freely (any topic) and uses SparkX only when data is needed;
  it keeps the recent turns of one conversation. Group replies stay in the report
  group; private replies only for leads, operators and report-group members. It
  changes ads only in write mode, as described above.
- The owner set every store's report timezone to `America/Los_Angeles`. Daily
  reports use the latest completed day; recent sales and orders are provisional
  (7–14 day attribution). Reviews use the current Pacific date at 08:30 Beijing,
  from local midnight through the verified SparkX hourly data cutoff. Compare the
  same hours on the preceding seven days (average amounts and counts per day,
  ratios from period totals). Display the actual cutoff. They judge each
  candidate campaign by its main product's own separate 30-day history,
  order value (the Skill's allowed spend per order T) and type (owner, Nov 2026).
  Review suggestions keep their numeric bids for campaigns outside managed groups
  (owner, Nov 2026); managed-group campaigns get group-level advice only.
- Recipients: the report group receives the daily and hourly cards and their Excel
  copies when enabled. The 总负责人 receives the daily report privately and the
  广告负责人 receives hourly alerts privately. Daily and hourly tables keep 运营
  last, lead copies name the affected operators first, and group @ mentions use
  the mapped operators of affected stores.
- Review access and layout (owner, Dec 1 2026): the administrator console and the
  configured 广告负责人 see all review pages. Start each page with the operator's name
  and their ads, then place that operator's review evidence and actions immediately
  below their own table. Use one Feishu card with expandable operator sections when
  the full review fits. All Feishu review sections start collapsed, including when
  card limits require a split. Tables have only real rows. Keep the overall review
  summary separate. Derive its comparisons from campaign rows with both the review
  day and the prior seven-day baseline. Count each campaign once, exclude opportunities
  and label zero-order spend as spend. Only include a storewide zero-impression
  finding when the impression count is explicitly zero.
  Keep all matched store notes and activity evidence and actions in the review.
  Split long notes into ordered, collapsed continuation cards at the message limit.
  All eligible mapped operators receive private review copies with their scoped Excel.
  Use authorized monitored shops for this audience. For operators without findings,
  list only their own stores and state that the review did not list anomalous activity.
  Limit each complete Feishu review card to five Markdown table blocks across panels.
  Optional group reminders
  carry neither review data nor Excel, including test sends. Keep the review and
  each destination independently switchable. Unmapped stores stay in the full
  review. Recheck every operator's current mapping before sending. Never route to
  or mention guessed people.
- Dated Excel copies are archived in `data/reports/`. The first sheet holds the
  message and complete detail for the recipient, with all table rows.
- Owner decisions (Nov 2026): SparkX's returned data and the requirements of its
  official Skills and `meta.hint` come first; JX's own task texts and output rules
  come second and give way on conflict. Texts are lean: conclusions, data and
  suggestions, with no footer or line about the data source, how the text was
  generated, query counts or the query/analysis process, and titles do not say
  "SparkX". Every sentence must carry information (owner, Nov 26 2026, replacing
  the earlier one-phrase rule): no reader notes even when a Skill or `meta.hint`
  asks for them (provisional or still-accumulating conversions, USD, data not
  updated), no overview of scope or store counts, no empty findings (「无」「本期无
  检出」); missing figures are 「—」. The bot puts an 「OK」 reaction on each question it is about to
  answer (once per question, never on one it will not answer). The console session
  is renewed while it is used (12 hours idle, 7 days at most).
- Console previews never queue anything. A test send (owner's explicit click)
  queues the server-side copy of a finished preview under `jx:test:` keys and
  `jx_test` receipts, with no 测试 wording in its title or Excel name (owner, Nov
  2026; the console still labels it): it never counts as a lane run or an hourly
  alert, and its recipients are re-checked like any other send.
- Re-verify the switch, delivery window and exact recipient (including each
  @-mention) before every send. Never resend a message that may have been
  submitted, and never replay old or retired messages. Lanes do not run until a
  SparkX token and a DeepSeek key are saved. Test Feishu only in the explicitly
  selected group and with the owner's recipients.
- Preflight scheduled report cards after adding the verified mentions. When a card
  exceeds the local limit or Feishu definitively refuses its card format or size,
  keep the original refusal and send one text copy to the same verified recipient
  in the same window. Do not use that fallback when submission is uncertain.
- Database changes are additive with backups and explicit persistence checks.
  Tables left by earlier releases stay untouched. Code rollback retains new
  historical evidence and never removes Docker volumes.
