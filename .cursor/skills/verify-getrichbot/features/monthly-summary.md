# Monthly summary

Monthly summary shows household income, expenses, and net for the previous month and the current month, using the raw rows. Three cards sit in one row above a Spending by category donut, and the donut sits above the table.

## Sub-features

- `month-open` shows the month table from the dashboard navigation.
- `month-september` shows September 2026 Food and Groceries from the seed.
- `month-august` shows August 2026 totals at zero because the seed has no August rows.
- `month-net` shows total expenses and a negative net for September.
- `month-tap` opens Sample cafe on Transactions with Fix tagging, clears a category filter, then Back to Month returns to the same Food list.
- `month-summary-cards` shows Income, Spent, and Left over in one row above Spending by category. This month is September 2026: Income `$0.00` with the caption `money in`, Spent `$30.90` with `money out`, and Left over `-$30.90` with `income - spent`. Spent matches Total expenses. Left over matches Net. Last month is August 2026 and shows `$0.00` on all three cards.
- `month-chart-default` shows the Spending by category panel above `From the raw rows`. It opens on `This month`, which is September 2026. The middle says `$30.90` and `+$30.90`. The legend says Food `$18.50` `59.9%` and Groceries `$12.40` `40.1%`.
- `month-chart-this` shows that same September 2026 donut. `This month` is already selected. Choosing `Last month` shows August 2026. August has no spending, so the panel says `No spending logged` and draws no circle. The three cards switch with that same choice.
- `month-chart-legend` opens the Food purchases in the table from the legend button `Food on the spending chart`. A second tap closes them.
- `month-chart-keep` keeps the chosen month after another screen opens and after a background refresh. Logout puts it back on `This month`.

## How to get to it (user POV)

- Sign in to the dashboard and choose `Month`.
- The Spending by category panel opens on this month. Tap `Last month` to see the previous month. Tap `This month` to go back.
- Tap a legend line, such as Food, to open that category's purchases in the table below. Tap it again to close them.
- Tap a category amount, such as `Food in September 2026`, to open the shop, date, and amount under that row. Tap it again to close it. Opening another amount closes the first.
- Tap a purchase line, such as `Sample cafe`, to open that purchase on Transactions with Fix tagging open. That tap also clears the Transactions category filter, the same way it clears the search box. `Back to Month` returns to the same list.
- There is no separate Telegram command for this table. The bot's monthly summary is written to the Google Sheet tab, which this local server does not use.
- In Telegram, `summary last month` and the message on the 1st show the same spent total, change, and categories as the last month donut. This local server does not start the bot, so Telegram is not driven here.

## Driving it with verify-dashboard

Preconditions:

- A fresh `launch` and a passing `doctor`.
- The browser is open and signed in as Alex.
- No category edit has been saved in this process. `Sample cafe` is still Food.

- **Open Month.** Choose `Month`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Month" --wait-text "Monthly summary"`. The heading is `Monthly summary`. The cards say `Income`, `Spent`, and `Left over`. The chart title is `Spending by category`. The table title is `From the raw rows`.
- **Read the default cards.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "Income" --contains "Spent" --contains "Left over" --contains "money in" --contains "money out" --contains "income - spent" --contains "$0.00" --contains "$30.90" --contains=-$30.90 --absent "Overspent"`. This month is September 2026. Spent is `$30.90`. Left over is `-$30.90`.
- **Read the default chart.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "Spending by category" --contains "Last month" --contains "This month" --contains "September 2026" --contains "$30.90" --contains "+$30.90" --contains "$18.50" --contains "59.9%" --contains "$12.40" --contains "40.1%" --contains "From the raw rows" --absent "No spending logged"`. This month is September 2026. The middle shows the spent total and the change from August. Capture it with `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-screenshot --path .cursor/skills/verify-getrichbot/artifacts/month/chart-this-month.png`.
- **Show last month.** Choose `Last month`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Last month" --wait-text "No spending logged"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "August 2026" --contains "No spending logged" --contains "Income" --contains "Spent" --contains "Left over" --contains "$0.00"`. Last month is August 2026. It has no spending, so there is no donut, and the three cards are `$0.00`. The table still shows September's `-$30.90` in the Net row. Capture it with `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-screenshot --path .cursor/skills/verify-getrichbot/artifacts/month/chart-last-month.png`.
- **Show this month.** Choose `This month`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "This month" --wait-text "59.9%"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "September 2026" --contains "$30.90" --contains "+$30.90" --contains "$18.50" --contains "59.9%" --contains "$12.40" --contains "40.1%" --absent "No spending logged"`. The September donut is back. Capture it with `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-screenshot --path .cursor/skills/verify-getrichbot/artifacts/month/chart-this-month.png`.
- **Open Food from the legend.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Food on the spending chart" --wait-text "Sample cafe"`. The Food list opens in the table. Run the same click again with `--wait-text "Spending by category"`, then `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --absent "20 Sep 2026 · Sample Visa"`. The list is closed again, so the next steps start from a closed table.
- **Read September.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "August 2026" --contains "September 2026" --contains "Food" --contains "$18.50" --contains "Groceries" --contains "$12.40" --contains "Total income" --contains "$0.00" --contains "Total expenses" --contains "$30.90" --contains "Net" --contains=-$30.90`. September includes both people's seed rows. August has no category amounts. The net amount is attached with `=` because it starts with a minus.
- **Capture the table.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-screenshot --path .cursor/skills/verify-getrichbot/artifacts/month/september.png` and `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-snapshot --aria --path .cursor/skills/verify-getrichbot/artifacts/month/september.aria.txt`. The artifacts show both month names and `-$30.90`.
- **Leave a category filter on.** Choose `Transactions`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Transactions" --wait-text "All categories"`. Choose `Transaction category`, then `Groceries · 0`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Transaction category" --wait-text "Groceries · 0"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role option --name "Groceries · 0" --wait-text "No Groceries transactions in September 2026."`. Alex is on Andy, so September Groceries is empty. Choose `Month`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Month" --wait-text "Monthly summary"`.
- **Open a purchase.** Choose `Food in September 2026`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Food in September 2026" --wait-text "Sample cafe"`. Then choose `Sample cafe`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Sample cafe, 20 Sep 2026 · Sample Visa, $18.50" --wait-text "Back to Month"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "Transactions" --contains "Back to Month" --contains "Sample cafe" --contains "Sample market" --contains "All categories" --contains "Save" --contains "Title" --contains "Category" --contains "Both" --absent "No Groceries transactions"`. Fix tagging is open on Sample cafe. The open row's button says Save. Both is selected. The category filter is cleared, so Sample market is visible and the control reads All categories.
- **Return.** Choose `Back to Month`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Back to Month" --wait-text "Monthly summary"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "Monthly summary" --contains "Sample cafe" --contains "Food" --contains "59.9%"`. The same Food list is open. The chart is still on This month.
- **Background refresh keeps the month.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py sheet-arrive --shop "Sample stall" --logged-by Alex --amount 7.25 --wait-text "$38.15"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "September 2026" --contains "$38.15" --contains "67.5%" --absent "No spending logged"`. The chart stays on This month and adds the new row.
- **Logout resets it.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Log out" --wait-text "Logged out"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-login --as alex --wait-text "Signed in as Alex"` and `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Month" --wait-text "Spending by category"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "September 2026" --contains "$38.15" --contains "67.5%" --absent "No spending logged"`. The chart is back on This month. The arrived row is still in this server, so the September total is `$38.15`.
- **Sheet entry.** Do not treat a Google Sheet `Monthly Summary` cell as this proof. This server never writes to Google. The on-screen table is the proof.

## Gotchas

- The table and the chart are household-wide. `Andy` or `FX` on Recent does not filter Month.
- The seed has no income row, so Total income is `$0.00`. A missing income category line is expected. Do not add a fake income row to make a richer table.
- After the recent-transactions recipe changes Sample cafe to Groceries, September Food disappears and Groceries becomes `$30.90`. Launch again before this recipe.
- August category cells are blank. August totals are `$0.00`. Do not fail the blank category cells.
- `--contains "-$30.90"` is read as another flag and the command stops. Use `--contains=-$30.90`.
- An unexpected month on the real Google Sheet is a bad raw date, not something this local table can repair.
- The legend button is named `Food on the spending chart`. The table amount button is named `Food in September 2026`. Use the exact name, because `browser-click` needs exactly one match.
- `--wait-text` reads the words on screen, not a button's aria label. Wait on `59.9%` or `Sample cafe`, not on `Food on the spending chart`.
- The legend and the table amount open the same Food list. If one of them opened it, the other one closes it.
- `dd4004` is dated August 2025, not August 2026, so it never reaches the August 2026 chart.
- The helper has no window size command. The panel stacks the donut above the legend on a phone width. Check that by eye in a narrow window if it matters.
