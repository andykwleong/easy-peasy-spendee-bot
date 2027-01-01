# TallyBot

TallyBot is a private household money bot for two people. You log spending and income in a shared Telegram chat. When email logging is turned on, the bot can also read a mailbox you choose and save a clear purchase, or money paid into the account. Confirmed rows are written to a Google Sheet you control. That sheet is the record. The bot does not keep a second copy of the numbers.

The same bot shows a private page for those two people. The page has four screens: Transactions, Cards, Month, and Eval. Transactions is every saved row in the month you pick, with a category filter, a search box, and a small mark for whether Telegram accepted the household group note. Cards shows each person's credit cards, and a tap opens that card's purchases under the card. Month shows household income, expenses, and the net, which is income minus expenses. Eval shows whether mail was logged, whether an emailed category was later changed, and whether Telegram accepted the group note.

Telegram stays focused on quick capture, confirmation, edits, and deletion. Screenshots and voice notes can be read when an OpenAI key is set, and nothing from them is saved until you confirm.

## How It Works

```text
Telegram chat, or mail in the mailbox you chose
  -> Railway-hosted Python bot
  -> optional OpenAI help for screenshots, voice notes, and plain-language edits
  -> Google Sheet (the record)
  -> monthly totals, card totals, and the private dashboard
```

A bank email is not sent to OpenAI. If a shop is not already known, a lookup sends only the shop name. When that lookup returns a short description, the model sees the shop name, that description, and your category list. It does not see the amount, the card, or the rest of the email.

## Features

- Logs expenses and income from Telegram text messages.
- Recognizes the two configured people. The sheet stores the names you set, such as `Me` and `My wife`. On the dashboard, both people see the buttons Andy and FX.
- Categorizes expenses using your private household category config.
- Appends every confirmed entry as raw transaction data to Google Sheets.
- Supports pending review when category or amount is unclear.
- Supports duplicate detection before logging repeated expenses.
- Supports natural-language delete, edit, and question handling when OpenAI is configured.
- Supports screenshot and voice-note extraction with confirmation before logging.
- Supports monthly fixed expenses confirmation.
- Sends 9am Singapore month-end fixed expense reminders when `TELEGRAM_CHAT_ID` is set.
- Sends a Telegram note that tags the card owner when a card with a spending limit reaches 90%. Later uses of that card send again, and at 100% the note says to use another card. A card with no limit stays quiet. The dashboard does not show this note.
- Updates `Monthly Summary` as a month-by-month P&L with total income, total expenses, net P&L, and cumulative P&L.
- Records a payment method for normal expenses using personal card, Cash, and PayNow buttons.
- Tracks personal credit-card spend against configurable calendar-month or billing-cycle caps.
- Tracks claimable or card-only spend in `Card Usage` so it affects card limits but not expenses or P&L.
- Shows each sender their own expense history for a chosen date or date range.
- Shows category spending breakdowns by month, including who logged each row and category totals.
- Supports undo for the last expense sent by a user.
- Keeps the bot private to configured Telegram user IDs.
- Shows a private dashboard for those same two people, with Transactions, Cards, Month, and Eval. It reads the Google Sheet. The signed-in person can type an expense in the box at the top. That text uses the same handler as a Telegram message. Payment and category questions stay on the page. A category on its own, such as Food, fills an expense that is waiting. It does not change the last bank-email row. If nothing is waiting, the page says to use Fix tagging and changes nothing. After the row is saved, the household group gets the same confirmation line. Fix tagging can correct a saved row's title, category, amount, card, or channel, and that correction is written back to the same row. Delete asks first. While that delete is working, the Delete button becomes a spinning circle and the row stays until it finishes.
- Saves a foreign purchase as an estimated Singapore-dollar amount. The original amount stays visible, for example `USD 20.00 at 1.2900 + 3.25% fee (estimate)`. An amount that is already in SGD is saved as written. If the exchange rate cannot be fetched, nothing is logged.
- Can log a clear bank email when email logging is turned on. A purchase is written immediately. Money paid into the account, including an incoming PayNow, a refund, a dividend, or interest, is written as household income in the category `Income - misc`. The last 4 digits on that account mail are the account, not a credit card. A forwarded mail uses the date written in the original message, not the date on the forward. An American Express alert uses the email's own time in Singapore instead of the clock printed in the body. If that time is missing, the row uses the current Singapore time. A payment sent out to a merchant is an expense. A statement stays quiet. A card purchase that is missing an amount, a date, or a card asks and is not written. A payment straight from a bank account is logged as PayNow with no card.

## Requirements

- Python 3.11
- Telegram bot token from [BotFather](https://t.me/BotFather)
- Google Sheet
- Google Cloud service account with Google Sheets API access
- Railway account for 24/7 hosting
- OpenAI API key for screenshots, voice notes, natural-language edits/deletes/questions, and richer extraction

## Google Sheet Tabs

Create a Google Sheet with these tabs:

### Raw Expenses

Header row:

```text
Entry ID,Timestamp,Date,Month,Logged By,Raw Input,Amount,Category,Description,Payment Owner,Payment Method,Payment Channel,Transaction Type,Input Type,Status,Telegram Chat ID,Telegram Message ID
```

`Timestamp` is time only, for example `21:34:12`. `Date` stores the transaction date.

`Payment Owner` identifies whose card or payment account was used. `Logged By` remains the person who submitted the expense, so personal history and sender-specific shopping categories remain accurate. If an old row has a `Payment Method` but no `Payment Owner`, the bot treats `Logged By` as the payment owner.

`Payment Method` is selected in Telegram for new normal expenses. Historical rows may be blank; they remain valid for monthly summaries but are not included in card tracking.

`Payment Channel` is how the payment was made, such as `Online`, `PayWave`, or `All`. The bot asks for this only when the selected card has channel-specific limits.

`Transaction Type` is one of:

- `Expense`
- `Income`
- `Fixed`

Existing old rows with a blank `Transaction Type` are still supported. The bot treats blank old rows as expenses unless the category starts with `Income -`.

### Fixed Expenses

Header row:

```text
Category,Default Amount,Active,Notes
```

Add your fixed expense categories here with default amounts. `Active` should be `TRUE` or `FALSE`.

### Monthly Summary

The bot can maintain this tab automatically. Rows are categories and P&L totals. Columns are months, for example `2026-05`, `2026-06`, and each cell is the total for that category and month.

The generated format is:

```text
Income categories
Total Income

Expense and fixed expense categories
Total Expenses
Net P&L
Cumulative P&L
```

Monthly values are formatted as dollar currency automatically when the bot rebuilds this tab.

If an unexpected month appears, for example `2023-05`, check `Raw Expenses` for a row with the wrong `Date` or `Month`. Fix the source row in `Raw Expenses`; do not only delete the column from `Monthly Summary`, because the bot rebuilds the summary from raw rows.

### Bot State

The bot creates this tab automatically when needed. It stores small markers so Railway restarts do not resend the same month-end reminder, final summary, or the same card-limit note for one purchase. When email logging is on, it also stores the Gmail place marker, whether email is paused, and a marker for each mail already handled. If Google rejects the Gmail sign-in, it also remembers that the one Telegram note was sent. Those markers stay in the sheet until you delete them, except the sign-in note, which is cleared the next time a Gmail read succeeds. A Railway restart does not log the same mail again, does not send the card note twice for the same purchase, and does not send the sign-in note again.

### Payment Methods

Create a `Payment Methods` tab. Each row is one payment method belonging to one person. The bot shows the sender's methods first. When both people have active credit cards and the transaction tabs include `Payment Owner`, a button at the bottom opens the other person's credit cards.

```text
Payment Method,Owner,Type,Cycle Type,Cycle Start Day,Active,Notes
Example Rewards Card,Me,Credit Card,Calendar,1,TRUE,
Example Rewards Card,My wife,Credit Card,Calendar,1,TRUE,
Cash,Me,Cash,Calendar,1,TRUE,
PayNow,My wife,PayNow,Calendar,1,TRUE,
```

You can add a column headed exactly `Last 4`. Put only the last four digits, for example `1234`. Leave it blank for Cash or PayNow. Cards that do not have this column still work. An emailed purchase matches the card by those four digits. The bank name in the card name is not required.

Use `Calendar` with a start day of `1` for a calendar-month cap. Use `Billing` and the day the rewards cap resets for statement-cycle cards. For example, `17` means the cycle runs from the 17th to the 16th. `Notes` is optional and ignored by the bot.

### Card Limits

Create a `Card Limits` tab. Add a row only when a card has a cap you want to track. A card with no row here is still selectable and appears under `Uncapped` in the card summary. If you prefer to list every card here, leave `Limit Amount` blank for an uncapped card; it is treated the same as having no cap.

```text
Payment Method,Owner,Category,Payment Channel,Limit Amount,Active,Notes
Example Rewards Card,Me,Food,All,750,TRUE,
Example Rewards Card,Me,Groceries,All,750,TRUE,
Example Rewards Card,Me,All,Online,600,TRUE,
Example Rewards Card,Me,All,PayWave,600,TRUE,
Example Rewards Card,My wife,All,All,1000,TRUE,
```

The `Payment Method` and `Owner` pair must match `Payment Methods` exactly. `Category` must be an existing expense category, or `All` for an overall cap. `Payment Channel` should be `All` unless the card has separate caps for channels such as `Online` and `PayWave`. A transaction can count towards both an overall `All` cap and category/channel-specific caps where they are configured.

If a card has multiple active non-`All` payment channels, the bot asks which channel was used after the payment method is selected. If there is only one non-`All` channel, the bot uses that channel automatically.

### Card Usage

Create a `Card Usage` tab for claimable or card-only spend that should affect card limits but should not be counted as household expenses.

```text
Entry ID,Timestamp,Date,Month,Logged By,Raw Input,Amount,Payment Owner,Payment Method,Payment Channel,Description,Usage Type,Status,Telegram Chat ID,Telegram Message ID,Kept Category,Kept Input Type
```

Use this for entries such as insurance claims, reimbursable healthcare, or other card spend that should not affect `Monthly Summary`.

`Kept Category` and `Kept Input Type` are filled only when a saved expense is marked as a claim on the dashboard, so it can be turned back into a normal expense later. They are not a category named Claim. A claim typed in chat before the row is saved leaves those two columns blank.

Rows in `Card Usage` are not expense-categorised. They count toward total card spend and `All` category card limits. They can still count toward channel-specific limits when a `Payment Channel` is selected.

If you manually delete a row from `Card Usage`, it is removed from card-limit calculations the next time you ask for card summary.

## Category Setup

Categories are user-specific and should stay private. The recommended setup is to store categories in your Google Sheet so you can edit them without changing code or Railway variables.

Create a `Categories` tab:

```text
Category,Type,Active,Shopping Owner
Food,Variable,TRUE,
Groceries,Variable,TRUE,
Shopping - Person A,Variable,TRUE,me
Shopping - Person B,Variable,TRUE,wife
Income - A,Income,TRUE,
Income - FX,Income,TRUE,
Income - Misc,Income,TRUE,
Rent or mortgage,Fixed,TRUE,
```

Create a `Category Keywords` tab:

```text
Keyword,Category,Priority,Active
dinner,Food,Normal,TRUE
lunch,Food,Normal,TRUE
grocery,Groceries,Normal,TRUE
electricity,Utilities,Priority,TRUE
shopping,Shopping - Sender,Normal,TRUE
income a,Income - A,Normal,TRUE
salary fx,Income - FX,Normal,TRUE
dividend,Income - Misc,Normal,TRUE
dividends,Income - Misc,Normal,TRUE
sale proceed,Income - Misc,Normal,TRUE
sales proceeds,Income - Misc,Normal,TRUE
interest,Income - Misc,Normal,TRUE
bonus,Income - Misc,Normal,TRUE
```

`Shopping - Sender` is special. It means the bot should use the category marked `me` or `wife` in the `Shopping Owner` column.

`Priority` keywords are checked before normal shopping/generic matching. Use them for important overrides, such as baby-related items or specific utility bills.

The category names in `Raw Expenses`, `Fixed Expenses`, `Categories`, and `Category Keywords` should match exactly.

Income category names should start with `Income -`. The bot uses that prefix to separate income from expenses in `Monthly Summary`.

Emailed refunds, PayNow, dividends, and interest look for a category named `Income - misc`, ignoring capital letters. `Income - Misc` on the Categories tab is the same name. The row is written with the spelling already on the sheet. If that category is missing, the bot asks in Telegram and does not invent `Income - A` or `Income - fx`, and it does not write the row. The monthly summary only shows categories that are on that list, which is why a missing name means nothing is written.

If a typed entry says only `income` and does not identify a specific income category, the bot shows buttons for the active `Income -` categories. Tapping a button logs the pending income immediately. Only the person who submitted the entry can choose its category.

Production category loading:

1. The bot loads categories from the Google Sheet tabs named by `CATEGORIES_SHEET` and `CATEGORY_KEYWORDS_SHEET`.
2. If no active Google Sheet categories are found, the bot stops at startup instead of silently using public fallback categories.
3. Use `/categorydebug` in Telegram to confirm the loaded source and category counts.

Do not use `CATEGORIES_JSON` in Railway for the normal setup. Keeping categories in Google Sheets avoids stale fallback categories appearing in `Monthly Summary`.

The public repo still includes [categories.example.json](categories.example.json) as a fallback/template for open-source users who do not want to use Google Sheet category tabs.

## Setup

1. Create a Telegram bot with BotFather and get the bot token.
   - If the bot is in a group chat, use BotFather to disable privacy mode so it can read normal expense messages.
2. Create a Google Cloud service account with Sheets API enabled.
3. Share your Google Sheet with the service account email.
4. Download the service account JSON file.
5. Copy `.env.example` to `.env` and fill in the values.
   - Local Mac setup: set `GOOGLE_SERVICE_ACCOUNT_FILE` to the JSON file path.
   - Railway setup: set `GOOGLE_SERVICE_ACCOUNT_JSON` to the full JSON file contents instead of using a file path.
   - For scheduled Railway reminders, set `TELEGRAM_CHAT_ID` to the group chat ID shown by `/whoami`.
6. Install dependencies:

```bash
/opt/homebrew/bin/python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

7. Run:

```bash
python -m getrichbot.bot
```

For Railway deployment, the repo includes `railway.json` with this start command:

```bash
python -u -m getrichbot.bot
```

Railway should use Python 3.11 from `runtime.txt`.

## Environment Variables

Create a local `.env` file from `.env.example` for local testing, and set the same values in Railway for deployment.

```bash
TELEGRAM_BOT_TOKEN=
GOOGLE_SHEET_ID=
GOOGLE_SERVICE_ACCOUNT_FILE=
GOOGLE_SERVICE_ACCOUNT_JSON=
CATEGORIES_SHEET=Categories
CATEGORY_KEYWORDS_SHEET=Category Keywords
PAYMENT_METHODS_SHEET=Payment Methods
CARD_LIMITS_SHEET=Card Limits
CARD_USAGE_SHEET=Card Usage
ME_TELEGRAM_IDS=
WIFE_TELEGRAM_IDS=
ME_LABEL=Me
WIFE_LABEL=My wife
ME_CARD_BUTTON_LABEL=Partner's Cards
WIFE_CARD_BUTTON_LABEL=Partner's Cards
RAW_EXPENSES_SHEET=Raw Expenses
FIXED_EXPENSES_SHEET=Fixed Expenses
MONTHLY_SUMMARY_SHEET=Monthly Summary
BOT_STATE_SHEET=Bot State
TELEGRAM_CHAT_ID=
OPENAI_API_KEY=
OPENAI_MODEL=gpt-5.4-mini
EXA_API_KEY=your-exa-api-key
FX_FEE_PERCENT=3.25
DASHBOARD_PUBLIC_URL=
EMAIL_LOGGING_ENABLED=false
GMAIL_OAUTH_CLIENT_ID=
GMAIL_OAUTH_CLIENT_SECRET=
GMAIL_OAUTH_REFRESH_TOKEN=
GMAIL_PUBSUB_TOPIC=
GMAIL_PUBSUB_AUDIENCE=
GMAIL_PUBSUB_SERVICE_ACCOUNT=
ME_FORWARDER_EMAIL=
WIFE_FORWARDER_EMAIL=
```

Never commit real secrets. Keep them in Railway variables or your local `.env`.

`DASHBOARD_PUBLIC_URL` is the public https address of this same app, once Railway gives you one. An example of the shape is `https://your-app.example.com`. Leave it blank until you have the real address. It is a web address, not a password. Until it is set, the Dashboard button in Telegram does nothing useful. You do not need to add `PORT` yourself. Railway already sets that, and the page listens on it. Opening the page reads the Google Sheet at that moment. It does not keep a second copy of the numbers. While the page stays open, it waits on a small signal in the bot's memory. When a row is saved, it reads the sheet again and updates the list. It does not read the sheet on a timer while nothing has been saved.

For categories, set `CATEGORIES_SHEET` and `CATEGORY_KEYWORDS_SHEET`. The running bot expects active category rows in Google Sheets.

Payment configuration is read only when you use the bot. It is cached in memory for one minute to keep payment buttons responsive. Use `/refreshpayments` or `/refreshpayment` after editing `Payment Methods` or `Card Limits` to apply a change immediately. No background payment-sheet polling occurs. Each confirmed expense also reads its transaction tab's header row so the bot can safely support both the old layout and the newer `Payment Owner` layout.

`Card Usage` rows are read when card summary is requested. Manual deletion from that tab removes the card-only spend from future card summaries.

## Private dashboard

The dashboard is a window onto the same Google Sheet. It does not add a second set of numbers. The signed-in person can type an expense in the box at the top of every page. While Send is working, the button fades and shows a small spinning circle, and the words stay in the box until the list underneath has finished reloading. That reload updates the list even if the cursor is still in the box. A background refresh still waits until you are not typing. After Send, the box is empty and the cursor stays there for the next expense. Each reply under the box has an X that hides that reply on this page only. Logging out or reloading the page clears those replies. Hiding one does not send anything to Telegram. The text is the same text they would send in Telegram, and it goes to that same message handler. Payment and category questions stay under the box. They are not posted to the household group. A category on its own, such as Food, fills an expense that is waiting in that box. It does not change the last bank-email row. If nothing is waiting, the page says to use Fix tagging and changes nothing. After the row is saved, the same confirmation line a group purchase gets is sent to the household group. The sheet write happens first. The Recent dot shows whether Telegram accepted that post. A command that starts with `/` stays in Telegram. Fix tagging can correct a row that is already there. Leave the page open. A saved purchase shows up on its own, without a browser refresh. A purchase dated today appears at the top. A purchase dated earlier stays on its date. The page opens on the signed-in person's button. Andy opens on Andy. The other person opens on FX. After that, the button you pick stays until you log out or reload. Choices such as Both and No category stay as you left them. A change typed straight into the Google Sheet still needs a browser refresh.

Two ways to open it, and only for the two Telegram accounts already allowed to use the bot:

1. On a phone, in the household group, send `/dashboard`. The reply says `open the dashboard here:` and shows one button, Open dashboard. That button opens the page in the phone browser. In a private chat with the bot, the same words appear and the button opens the page inside Telegram. Anyone else sees a lock.
2. On a computer, open the same address in a browser. The first screen is a lock with **Log in with Telegram**. After you confirm, that browser remembers you for 30 days, so a bookmark does not ask every time. **Log out** forgets it immediately. On a shared computer, log out when you are done, because someone else using that browser could see the page until then. This memory stays in that browser. It is not written into the Google Sheet. If you change the Telegram bot token later, those remembered logins stop working and the person logs in again.

The page rearranges itself. A narrow window uses the phone layout. A wide window uses the desktop layout.

It shows transactions for the month you pick, for Andy, FX, or both, card summary, and the household monthly income, expenses, and net. Card-only rows stay out of household spending and still appear on Transactions for the month of their date. Income is for the household, not split by person. On Cards, the Andy and FX buttons switch whose credit cards you are looking at. The colours stay the same as Telegram: green under 60%, yellow from 60% to 79%, orange from 80% to 94%, red at 95% or more. A card with no limit still shows, and it does not get a made-up percentage. The page keeps the coloured bar and the percentage number. It does not print the colour name under the bar, and it does not show a row of colour explanation boxes.

Tap a card and that card’s purchases open directly under it. Tap the same card again and they close. Opening a different card closes the one that was open. Capped cards stay in the capped group, and uncapped cards stay in the uncapped group. The list is not placed under every card. Each line shows the shop, the date, and the amount. A purchase is included when the payment owner and the payment method match that card, for the dates already printed on the card. If the payment owner was left blank, it still counts as the person who logged it, the same way the card total does. Card-only spend is included. Income is not. Andy and FX still switch whose cards you are looking at. Tapping does not read the sheet again. The open or closed choice stays on the Cards screen only. Switching person, leaving Cards, logging out, or reloading closes it. That choice is not saved.

Next to Andy and FX, Cards has **Current** and **Previous**. Current is this card cycle. Previous is the last cycle, the same dates as `card summary last month`. Each card still shows its own dates. On Previous, the heading says **Card summary - Last cycle**. Under the heading, the spent total is for the person whose chip is selected, Andy or FX. That total adds up the credit cards that person would see, including a card with no limit. Cash, PayNow, and a bank account are not in it. A person with no credit card shows $0.00. If only one person is set up, one total is shown. Previous does not send a limit note and does not change the sheet. Switching cycle reads the sheet once, the same way switching person does. The choice stays until you log out or reload. It is not saved. There is no timer and no extra memory of those totals.

At the top of Month, three cards sit in one row: **Income**, **Spent**, and **Left over**. Income is money in. Spent is money out, and it matches the Total expenses row in the table below. Left over is income minus spent, and it matches the Net row. A leftover of zero or more is green. A leftover below zero is red, with a minus sign before the dollar sign, such as `-$320.50`. The label stays Left over. An empty month shows `$0.00` on all three cards. The cards follow **Last month** and **This month**. **Spending by category** is a donut chart under those cards. It opens on this month. **Last month** switches to the previous month, and **This month** switches back. The middle shows the amount spent and the change from the month before, in the same words as the Telegram recap. Each legend line shows the category, the amount, and its share. Tap a legend line to open that category's purchases in the table below. A blank category shows as No category. A negative row is not drawn. The line under the chart says how much was left out. If nothing was spent, the panel says No spending logged. The chart and the table come from the same rows, so they match. Switching months uses the rows already on the page and does not read the sheet. The choice stays while you use the page, including after a background refresh or another screen. Log out or reload and it opens on this month again. It is not saved.

On Month, tap a category amount and the purchases in that number open under the row. Each line is the shop in bold, the amount on the right, and the date underneath, newest first. When that purchase has a card, the card name is on the date line after a dot, in the same grey as the date, such as `3 Dec 2026 · Sample Visa`. A purchase with no card shows the date only. Income has no card. They add up to the number you tapped. Tap the same amount again to close it. Opening another amount closes the first. This uses the rows already on the page. It does not read the sheet again. Card-only rows are not in the list. The Andy and FX buttons on Transactions do not change these lists. Leaving Month, logging out, or reloading closes the list. That choice is not saved. Tap one of those purchase lines and the page opens Transactions on that purchase, with Fix tagging already open. The month and year match the purchase. Both is selected, the search box is empty, the category choice is cleared, and No category is off. If Both was not already selected, or No category was on, the page reads the sheet once, the same way those buttons do. There is no timer. **Back to Month**, next to that open editor, returns to Month with the same list open. That link lives on this page only. Logging out, reloading, or using the Transactions, Cards, Month, or Eval buttons forgets it. It is not saved. If that purchase is no longer in the list, Month stays open and says **That transaction was deleted or changed.** A purchase that was moved onto the card, with the same entry id, opens as a card-only row. A background refresh does not close the open editor and does not jump the page.

On a wide screen, each recent row keeps the shop and date on the left, the category in one fixed column, who logged it in the next fixed column, and the amount and card on the right. A card name on that row starts with Card. PayNow and Cash/PayNow are shown as Cash/PayNow, then the owner. When the owner is blank, that name is the person who logged the row. A narrow window stacks those lines so the phone layout still fits.

A confirmed expense with a blank category is highlighted on Transactions. Transactions has a **No category** control. Turning it on shows only those rows. Turning it off shows the full list again. That switch reads the sheet the same way the person switch does. Card-only spend is blank on purpose and is not treated as a missing category.

Transactions opens on the current calendar month. Singapore's date decides which month that is. Every confirmed row in the month you pick is listed, including one dated later in that month, and including an older month that already has a row. Under the title there is a month dropdown and a year dropdown. Together they can open any month that has a saved row, not only this month and last month. The current month and year are selected when the page opens. If that pair has no rows, the page says **No transactions found**. Choosing a month or a year filters the rows already loaded. It does not ask the Google Sheet again, because the page already loaded every month that has a row. The month and year stay while you use the page, including if you open another screen and come back. Log out or reload the page and Transactions is on the current month again. The choice is not saved.

Under the title, next to those dropdowns, Transactions has a search box. Type a shop, a category, or an amount, and the other rows already on the page for that month hide. Clear the box and that same list comes back. Each letter looks only at the rows already loaded. It does not ask the Google Sheet again. The words stay while you use the page, including if you open another screen and come back. Log out or reload the page and the box is empty again. The words are not saved. Andy, FX, Both, and No category stay on the right of the title. Cards, Month, and Eval do not have this box.

Between the month and year dropdowns and the search box, Transactions has **All categories**. On a phone that control sits on its own line and uses the full width. Open it and the categories are grouped Expense, then Fixed, then Income, the same order as Fix tagging. Each name shows how many purchases in the month and person you are looking at use it. A category with none is grey, and you can still choose it. A saved purchase whose category is no longer on the list appears under Old, with old in the name. **All categories** at the top clears the choice. You can pick one category at a time. The control turns green, and a green bar above the list shows the category, how many purchases, the month, the total, and **Clear**. If that list has both income and spending, the bar shows those two totals separately. Income is not added to spending. A claimable card-only purchase has no expense category, so it stays in the full list and does not appear once a category is chosen. The choice works with the month, the year, Andy, FX, Both, and the search box. Choosing a category turns **No category** off. Turning **No category** on clears the category. If the search finds nothing in that category, the page says **No Food transactions match that search.** If the category has no rows that month, it says **No Travel transactions in December 2026.** Both lines include Clear. The choice stays while you use the page, including a background refresh, a refresh that fails, a Fix tagging save, and another screen. Log out or reload and it is back to All categories. It is not saved, and there is no timer. If you change a purchase to another category while the filter is on, that purchase stays on screen until you close Fix tagging. The count and the total update when the save finishes. Saving still shows beside the control you changed.

The person buttons on Transactions and on Cards say **Andy** and **FX** for both people. They are not "me" or "my wife", and they do not swap when the other person opens the page. Andy is the first configured person (`ME_LABEL`). FX is the second (`WIFE_LABEL`). If one of those configured names is already Andy, or is exactly FX, that name keeps that button and the other person gets the remaining button. **Both** and **No category** stay. The name stored on each row does not change, and expense or income categories are not renamed.

Each recent row says **Logged by Andy** or **Logged by FX** under the category. Those are the same two people as the buttons. The words stay the same whoever opens the page. The Google Sheet still keeps the original Logged By name. Eval and the "Signed in as" line still show that stored name.

Each recent row can show a small dot. Green, with the words **Message sent**, means Telegram accepted the note in the household group. Red, with the words **message fail**, means the first try and one retry both failed. A row with no saved result has no dot and no label. Older rows stay like that. The result is one line on the **Bot State** tab, named `group_post:` plus the entry id. The line is only `Message sent` or `message fail`. It does not store the email or the card number. The page reads those lines when it loads, so a restart still shows the dot. If that read fails, the rows still show and the dots are left off. There is no timer and no extra background read.

The sheet row is saved before Telegram is asked. A slow or failed Telegram note does not block the save. The failed note is tried once more in the background. There is no third try. A restart in the short moment after the first failure, and before that retry finishes, leaves the row with no dot.

**Eval** sits after Month. A month picker and **All time** filter the three blocks on the page. Mail and categories use the day the mail was handled. Group notes use the expense date. The month you pick stays until you reload the page. It is not saved, and picking a month does not read Gmail or the sheet again. The numbers already on the page are filtered.

Email logging leads with the percent of mail that was logged, then how many were logged and how many were not. A reversal that removed the original charge counts in that logged percent. It is not listed with the mail that was not logged. A reversal that cannot find the original charge is still not logged. An older row can still say not logged even though the charge was removed. The short reason already stored on that row is how the bot tells them apart. `reversal` means the charge was removed. `reversal_missing` means it was not found. When the bot starts, it reads the hidden Eval Log tab once and changes a `reversal` row's result to handled. Opening Eval does the same check on the read the page already makes. Only that result cell is written. If it already says handled, nothing is written. A `reversal_missing` row stays not logged. The subject line is not used, so a mail that was not logged for another reason stays not logged. This does not open the mailbox, does not call a model, and does not run on a timer. If the sheet does not save the change, the row stays not logged, the problem is written to the bot log, and the next Eval read tries again. Restarting the bot tries once at startup as well. Nothing else on the row is rewritten. Each of the three percents is coloured the opposite way from a card limit, because a high percent is the healthy one. Green is 95% or above, orange is 80% to 94%, yellow is 60% to 79%, and red is below 60%. The Cards screen keeps its own colours. The three headings are **Email successfully logged**, **Categories successfully matched**, and **Telegram message successfully sent**. Each mail that was not logged is its own rectangle, with the date, the sender, the subject, and a plain reason. Tap that rectangle to read that one message. Tap it again to close it. The message is not left open. It is read from Gmail at that moment and is not saved. A full card number in that view is masked, and the last 4 digits stay. The page then shortens what you see. It drops the forwarding header, a second copy of the same text, and the bank footer after the purchase, and it folds extra blank lines into one. The purchase line stays. **Show full email** puts the untrimmed text back in a box you can scroll. The short view has no height cap. The reason the mail failed sits above that text. If that text would sit below the window, the page moves the open card up under the top bar. Closing the card does not move the page. **Fix it in Cursor** stays closed until you open it. Logging still reads the full mail. This shortening is only for the page. A very long mail is cut after 12,000 characters, with a line saying the rest is not shown. If that one mail cannot be read, the rectangle says so and the rest of Eval stays. When a mail is not logged because the amount, date, or card could not be read, or because a foreign amount could not be converted, the bot reads that one message again and says what went wrong, what it would log, and why the rules failed. A statement, salary, reversal, possible duplicate, or a mail that is gone is left as it is, with no Approve button. A foreign amount such as MYR427.95 is converted to Singapore dollars with the reference rate and is not saved as if it were already in SGD. A yen sign before or after the amount is not saved as Singapore dollars. JPY or CNY counts only when it is written next to that yen amount. A mention of those codes somewhere else in the mail does not change the amount. If the yen amount has no code beside it, or both codes, nothing is logged. An amount written with 円 or 元 is not logged either, and it is not treated as yen or yuan. The check of a new unlogged mail happens after the reply to Google, so that reply is not held up. Tapping Approve twice at the same time still writes one row. Approve writes that one row the same way an emailed purchase is written, including the household note. Dismiss only remembers the choice. A second Approve does not write a second row. If the model cannot be reached, or the mail is gone, the page says so and nothing is logged. The diagnosis is kept in the hidden Bot State tab until you approve or dismiss it. The mail text is not saved there. If the problem is a missing card last 4 on the Payment Methods tab, the page tells you which cell to fill and does not offer a note for Cursor. Otherwise it offers a note you can copy and paste into Cursor. The bot does not open a pull request and does not change its own code. Each group note that was not sent is its own rectangle too. Tap it to see that the purchase is still on the sheet and Telegram did not accept the note. Tap it again to close it.

Categories show the percent of email purchases left as they were logged, how many were left, how many were changed later, and those changed rows with the first category then the final one. The changed rows are newest first. The day is the day the mail was handled. The clock is the time stored on that purchase, so two changes on the same day put the later one first. The first choice on a blank category, including a mixed shop, is not a change. A change is a category edited after the row already had one. A category that came from nowhere is not counted as a miss on its own.

Telegram message successfully sent shows the percent of group notes Telegram accepted, how many were sent, and how many were not. The notes that were not sent are listed newest first. The time is the date on the row and the clock stored with it. A normal expense and a card-only row share that one list. A row with no result yet is left out. The shop, amount, date, and who logged it stay on the rectangle. The note that Telegram did not accept it appears only after you tap. The green and red dots on Recent stay as they are. Eval does not score category guesses.

Fix tagging, on a recent row, is how you correct that row. The open panel's button says **Save**. It writes the title, the category, the amount, and the card the same way as before: when you pick a category, card, or channel, or when you finish the amount or the title. The title is the shop name already shown on the row. That name is the Description cell on Raw Expenses (column I). Card-only rows use the description cell that is already on Card Usage. No column is added and none are reordered. Spaces at the ends of a title are removed. A blank title is not saved. A title longer than 80 characters is not saved. Saving a title does not change the amount, the date, the category, or the rest of the row, and it does not rebuild the monthly totals. Old rows are left as they are until someone edits that one title. If a row has no title, the box shows a hint instead of opening blank. Inside that same panel, next to the category, a purchase that already has a card has **Claim**. It is not a button on the row, and there is no Claim category or Claim filter. Tap Claim and that purchase stays on the card but leaves household expenses, so the monthly total no longer includes it. The same spot then says **Add a category - not claimable**. A card-only row reads **Claimable - Added to card expense only**. Tap Add a category - not claimable and it is a normal expense again, with the same category, card, channel, amount, date, and person who logged it. The card's owner stays the payment owner. Income, a fixed expense, and a purchase with no card do not get Claim. If there is no card, the panel says this purchase has no card, so it cannot be a claim. The sheet is saved when you tap Claim or Add a category - not claimable. While that save is working, that control shows the same spinning circle as Delete. While a category, title, amount, card, or channel save is working, a small spinner and the word Saving sit beside that control. The other controls in that open row wait, and the value you just chose stays on screen. If the save fails, the spinner goes away, the controls work again, and the row shows the last saved value with a red warning. If the page is still waiting after 30 seconds, it stops waiting and the warning says to refresh to check whether it saved. Deleting a row while a save is still running clears that spinner. Saving one row does not close a different row you opened afterwards. A finished save still shows the green saved line. If you press Save for a changed title or amount, the panel stays open until the sheet answers, then it closes. An **X** on the open row closes Fix tagging without saving and without deleting. If that save does not finish, the purchase is left where it was. Either of you can change the title, the category, the amount, the card, or the payment channel when that field applies. The category list shows expense categories first and income categories last. On an expense, a **Fixed** group follows those names. The names in that group are the fixed categories from the sheet. Picking one keeps the row an expense, so `confirm fixed` does not remove it. That command only removes rows marked Fixed. It saves straight away, the same way any other category does, including the shop keyword on an emailed purchase. Telegram does not show this group. Picking an expense category on an income row changes that row to an expense and keeps the card already stored on it. Picking an income category on an expense row changes that row to income and clears the card, because income has no card. Card-only spend has no expense category. The sheet updates when you pick a category, card, or channel, or when you finish the amount. It does not ask "are you sure", and it does not save on every keystroke. Payment owner follows the card you pick. Logged by stays the person who logged the row. If a card has only one channel that is not All, that channel stays. If it has no channel choice, the page does not invent one. Monthly totals and card totals are calculated again from the rows.

Delete, on a recent row, does ask first. The first tap opens a popup with the shop, the amount, and the date. Nothing is removed yet. Cancel closes the popup and leaves the row. Confirm starts the delete. While that is working, the Delete button is replaced by a spinning circle. Cancel stays on the popup. A second tap does not start another delete. The row stays on the list until the sheet answers. If the delete fails, the circle goes away, Delete comes back, and the popup shows the error. The row stays. When it succeeds, that one row is removed from the Google Sheet. The monthly totals are then calculated again from the rows that remain. Card-only rows in the Card Usage list use the same popup. Either of you can delete a row.

Before the computer login can finish, tell BotFather that this website belongs to your bot. Open BotFather, choose your bot, and use Login Widget or `/setdomain`. Add the dashboard address. Until that is done, the computer button may open and then stop. Until `DASHBOARD_PUBLIC_URL` is set on Railway, the button in the chat does nothing useful. The expense chat keeps working either way.

The page is served by the same Python process that already runs the bot (`python -u -m getrichbot.bot`). It is not a second Railway service. Opening the page reads the sheet. Fix tagging writes the correction back to the same row. Delete writes only after you confirm, and it removes one row. When email logging is on, Google’s mail tap arrives on this same process.

## Email logging

Email logging is off until you turn it on. If the Gmail settings are missing, the bot still starts and the chat works as before. Nothing is read from a mailbox.

When it is on, Google taps the bot as soon as new mail arrives. The tap is not the mail. The bot then fetches that message. It can only read mail. It does not send mail, and it does not use your bank login. The Gmail sign-in is separate from the Google Sheets key. The mail itself is not sent to OpenAI. For a shop that is not already a keyword, only the shop name is sent to Exa, and only that name plus Exa's short description and your category list are sent to the model.

A purchase in another currency is saved as an estimated Singapore-dollar amount. The original amount stays in the description, for example `MYR 427.95 at 0.31325 + 3.25% fee (estimate)`. The rate comes from Frankfurter for the date on the purchase. The request sends only that currency and that date. It does not send the amount, the shop, or the card. The bot waits 5 seconds, tries once more, then stops. If the rate does not come back, nothing is written and Telegram asks you for the SGD amount. An amount that is already SGD is saved as written. `US$20` is US dollars and is converted. `$20`, `S$20`, and `SGD 20` stay Singapore dollars, with no fee and no rate lookup. The same 3.25% fee is added for every card. Change it with `FX_FEE_PERCENT`. A rate the bot has already fetched is remembered until the process restarts. A restart clears that memory. It is not stored in the sheet. Typing `lunch 20 USD` in Telegram or in the dashboard box uses the same conversion. A yen sign on its own asks whether you mean JPY or CNY, and nothing is logged until you answer.

What gets written:

- Every mail in the agent inbox is read. The subject is not a gate. If the body has one amount, one date, and one card, the row is written. The word "on" is not required. A date anywhere in the mail can look like `09/10/26`, `09/10/2026`, `09 Oct`, `09 OCT`, `08/OCT/2026`, or `05-Nov-26`. Gmail’s date on a forwarded mail is not the purchase date. A line such as `Date: Thu, Nov 5, 2026 at 10:20 AM`, or a `Fwd:` date line, is the forward wrapper, so the bot ignores it. Only a date written in the original message counts. An American Express alert is the exception. The row date and time come from the email's own timestamp in Singapore time, and a foreign amount uses that same date for the rate. The clock printed in the American Express body is not used. If the email has no usable timestamp, the row uses the current Singapore time for both. Other banks stay on the date in the body. One date there is enough. If the original message has no date, the bot still says the date was missing and does not write the row. A clock time such as `11:26` or `23:25` is not part of the date. If the month has no year, the year comes from another date in that same mail, otherwise the current year. A label such as `Transaction date` or `Date & Time` can be on the same line as the date or on the line above it. A clock time may still sit between a date and a shop, such as `on 05/10/26 14:22 at fp*Food Panda` or `on 05/10/26 2:22PM at fp*Food Panda`. A missing clock time does not block the row. If the rest of the mail mentions another amount or another card, the bot uses the amount and card in that first purchase sentence. The amount can be `SGD231.66` or `SGD 231.66`, including after `Amount:` or `Transaction amount`. `SGD .95`, `S$.95`, and `SGD.95` are 95 cents. A plain `95` is not read as 95 cents. The card can be `card ending 1111`, `ending 1111`, `****1111`, `XXXX-XXXX-XXXX-1111`, or `card (-1111)`. `Card ending in` followed by a longer number uses the last 4 digits, then matches the Payment Methods sheet. The last group of 4 digits is the card. `A/C ending 3333`, `account ending 3333`, `a/c XXXXXX3333`, and `account XXXXXX3333` are a bank account, not a card. That payment is logged as an expense with payment method PayNow. The card, the card owner, and the channel are left blank. It is not matched to Payment Methods and it is not counted on a card. A missing shop still logs. A longer unbroken number, such as a transaction reference, is not a card. `(UEN ending ABCD)` is not a card, because it has no 4 digits. The shop is the text after `To`, `Merchant`, `Shop`, `Transaction details`, or `Description`. The label may use a colon, and the value may be on the next line. A line that is only an email address, such as `To: <person@example.com>`, is skipped, and the next real shop line is used. An email address is not saved as a category keyword. For `To: SAMPLE MERCHANT (UEN ending ABCD)`, the shop is `SAMPLE MERCHANT`. The existing "at the shop" line still works, including a shop that sits after the card, such as `your card (-1111) at SAMPLE SHOP`. A parenthesis cut off at the end of that shop, with no closing mark, is not part of the shop name. A missing shop still logs. If a purchase has an amount but the date or the card is missing, Telegram names that missing piece and does not write. That reply is the same for every bank. A mail with no amount and no card stays quiet. A bank mail that has an amount, a date, and a card, but does not match a known purchase shape, is not written. It waits on Eval for approval. The last 4 digits match the `Last 4` column. If the body already contains a category name from the sheet, that name is used. That includes an income-tax mail whose body names the income-tax category. The bot does not invent a category name. It first uses the same keyword list as a typed expense, and it also matches when the category name is part of the shop. A shop such as `fp*Food Panda` lands on food when the word `food` is a keyword or the category is named `Food`. Who forwarded the mail is Logged By. The card’s owner is Payment Owner. The last 4 digits are not written on the expense row.
- A refund whose subject is `Your transaction has been refunded` is written immediately as `Income - misc`. It does not change or remove the original purchase. There is no card on that income row. Income is household income. The card total still includes the original purchase, because the refund is income and not a reversal.
- A mail whose body says reversal is not a new purchase and is not `Income - misc`. The bot looks for the logged expense with the same amount, the same card last 4, and that shop text, and deletes that row. Telegram says the original charge was reversed and removed. If no row matches, Telegram says so and nothing new is written.
- Dividends and interest are written the same way, immediately, as `Income - misc`.
- PayNow whose subject is `UOB-PayNow transfer received` is written immediately as `Income - misc`. That is money paid into the account, including an amount such as `$25`. The four digits on that mail are the account number, not a credit card. A row of X’s plus four digits, `A/C ending`, and `account ending` are not read as a card, and they do not stop the row. There is no card lookup, no last 4, and no channel. A payment sent out from an account to a merchant, with an amount and a date, is an expense. It is not `Income - misc`. When the last 4 digits come from `A/C ending` or `account ending`, the payment method is PayNow and there is no card. The row title is the person or account the money was sent to. A `To:` name is kept, and a trailing `A/C ending` on that name is left off. A NETS or transfer sentence uses the name after "to". If there is no name, the title is `PayNow transfer`, `PayNow to mobile ending …`, or `PayNow to UEN ending …`. It is not left as `email:`. A card purchase with no shop uses the card name plus the word payment. A transfer note with no amount is not written. A bank alert that arrives as a web page is turned into lines first, so `To:` at the start of a line is the recipient. Words such as failed or refunded on a NETS QR payment were not in the mailbox, so those notes are not treated as a special case. A row already saved as `email:` stays that way until you edit the title.
- A card purchase with `From:` a card ending and `To:` a shop is an expense. The card stays on the row. A shop lookup that picks an income category does not turn that purchase into income. GPAY and Grab use the transport category already on the sheet: the category named Transport, or the category whose keyword is exactly `transport`. The bot does not invent that name. If neither is on the sheet, the expense is logged with a blank category and Telegram says the category is missing. That shop is not looked up. A later category correction saves the shop as a keyword.
- A bank statement is skipped, so it is not added to Eval and Telegram is not pinged. That covers the subject `Your eStatement/eAdvice is ready for viewing`, a subject that contains `e-Statement`, `eStatement`, or `electronic wealth report`, and mail from `documents@ocbc.com` or `estatement@ocbc.com`.
- A purchase that has an amount but is missing the date or the card asks in Telegram, names the missing piece, and is not written. A mail with no amount and no card stays quiet. A bank mail that does not match a known purchase shape waits on Eval instead of being written. Salary still asks and is not written.
- If `Income - misc` is missing from the sheet, the bot asks and does not write. Capital letters do not matter. The row uses the spelling already on the sheet.
- A letter-and-digit code in a footer, such as a made-up `SPS0FYI304` or `FYI304`, is not an amount and not a currency. The bot does not send an unknown-currency message for that code. A currency written against the digits still counts, including `100THB`, `12.00GBP`, and `5USD`, for a typed message and for email.
- Mail whose subject contains `Removed from Apple Pay`, `Card Wallet Removal`, `provide your feedback`, `Rewards Redemption`, or `Frequent Flyer Miles` is skipped. Mail from `serviceinfo@dbs.com` is skipped too. Telegram is not messaged.
- If two people forward the same bank alert, the second copy is skipped as a duplicate and Telegram is not messaged. A bank reference decides that when the mail has one, and each reference is read only from that bank: a DBS received-transfer `Transaction Ref`, a DBS card ref of `SP` followed by digits, a DBS NETS ref, or an OCBC DuitNow ref. A shop name that starts with `SP` is not a reference. If there is no reference but the mail has a bank time, the second copy is the same alert only when the bank sender, subject, amount, bank date and time, card or account ending, and merchant or payee all match. The time keeps the seconds when the bank gives them. For incoming PayNow, the payee is the payer on the `From` line. Who forwarded the mail is not used. An American Express alert can still be the same alert when the body time matches, including the seconds and AM or PM. `8:15:46 PM` is not read as `15:46 PM`. UOB card alerts have a date and no time, so they are never merged automatically. If a UOB card alert matches one already logged, Telegram asks and the second copy is not written. The question names the amount, the shop, and the date. Reply to that message with `log it` to log that payment, or `skip` to leave it. Each open question is kept, so two waiting payments can be answered separately. The question keeps the Gmail message id in Bot State, so a restart can still finish it. There is no timer. Only a recognised Telegram user can answer. A FAST transfer from the other person's account into the joint account is still skipped as an own-account transfer.

You can forward a whole bank, not only one kind of alert. The bot keeps a purchase and leaves the rest out.

- A DBS NETS Scan & Pay mail is a purchase. The amount can sit after a label wrapped in stars, such as `*Amount: *S$1.80`, and the shop is the `To` line. It is paid from a bank account, so it is logged as PayNow. It is not a card.
- A card mail that says a transaction was made `at SAMPLE SHOP on 6 Dec 2026`, including `Card ending in` and a longer number, is a purchase. The last 4 digits are matched to Payment Methods. The bot does not decide whose card it is from the bank name.
- A payment that says it `was unsuccessful`, or whose subject contains `Unsuccessful`, is not logged.
- A DBS mail that says `Your GIRO deduction is successful` is not logged. A UOB income-tax debit that says `Inward DR - GIRO` is still logged.
- A card-bill payment, a bill-due reminder, an online statement, a spend-limit update, and marketing are not logged. Marketing includes a subject that starts with `<ADV>` and mail from `marketing.citibank.com.sg` or `services.citibank.com.sg`.
- A card alert whose shop or description is `PARKING.SG - PENDING` is a temporary hold. It is not logged. Letter case does not matter, and extra spaces or a different dash still count. The later `PARKING.SG BILL` charge is logged as usual. The word `pending` elsewhere in the mail does not skip a real purchase.
- A transfer between your own accounts is not logged, in either direction. `OWN_ACCOUNT_LAST4S` is the last 4 digits of those accounts, separated by commas. `1111,2222` in `.env.example` is a fake example. `OWN_ACCOUNT_NAMES` is the full names the banks print, also separated by commas, such as `PERSON A NAME,PERSON B NAME`. A name counts only when the whole name matches, not a shorter word inside it. `OWN_MOBILE_LAST4S` is optional. It is the last 4 digits in `MOBILE ending` when the bank hides the PayNow name. If both the account list and the name list are blank, the bot writes one warning when it starts, and that transfer is not written as a row. It waits on Eval for approval, with the reason `unknown_format`. Money that someone else pays you, including PayNow, stays income.
- A UOB NETS QR mail uses the shop name after `to` and before `on your a/c ending`.
- Each skipped mail is one line on the hidden Bot State tab, `skipped:` plus a short reason such as `giro`, `own_account`, `bill_payment`, `statement`, `marketing`, `notice`, `parking_hold`, or `duplicate`. Telegram is not messaged. The email text and the card number are not stored. The model is not called. A same-alert marker is also stored in Bot State after the first copy is logged, so a restart still recognises the second copy. That marker is a hash. It does not keep the mail body or the card number. There is no timer.
- A bank mail that is not one of the known purchase shapes, and not one of those skips, is left on the Eval page for a one-tap approval. It is not written by itself. A purchase the rules already understand does not make an extra model call.

If the shop is not already in that keyword list, and the mail body does not already name a category, the bot looks the shop up once. It sends only the shop name, with a payment prefix such as `fp*` removed, to Exa. Set `EXA_API_KEY` in Railway. The placeholder in `.env.example` is fake. It does not send the amount, the card, the last 4 digits, or the rest of the email. The lookup is one request when the mail arrives. It is not a background check, and it is not repeated on a timer. There is no retry. Exa returns a short description. The model already configured, `gpt-5.4-mini` unless you change `OPENAI_MODEL`, then gets that description, the shop name, and the category names already on the sheet. It must pick one of those names or say it cannot. It does not invent a name. The amount, the card, the last 4 digits, and the rest of the email are not sent to the model. The chosen category is saved with the shop on the Category Keywords tab, so the next mail for that shop is not searched again. If that sheet write fails, the purchase is still logged. If the Exa key is missing, Exa fails, or the model cannot pick, the row is still logged with a blank category. Telegram then says:

```text
Logged $16.31 at Sample Cafe - 8 October 2026 via Sample Card (All) [e9e56c]
Category is missing. Reply to this message with the category.
```

A category typed on its own, with no reply, attaches to the bot message immediately before it. A reply to an older bot message attaches to that older row only. The dashboard category picker updates the same row. The link is the Telegram message id stored on the row, so a restart does not forget it. Saving the category also saves that shop as a keyword when that shop has been used for only one category. Changing that email’s category later, on the dashboard or in Telegram, points the saved shop at the corrected category when the shop is still one category. If the shop has already been more than one category, the row changes and the shop is not pinned.

A shop that already has confirmed expense rows is handled before any keyword or lookup. If those rows all use one category, the new charge uses that category. If they use more than one, the bot does not guess and does not look the shop up. Telegram shows buttons for the categories already used for that shop. Only the person who submitted the mail can tap one. A reply to that same bot message, naming one of those offered categories, updates the same row. The tap and the reply both update that row only. Neither saves a keyword that would force the next charge into the chosen category. The button list is stored in Bot State under that row’s entry id, with the category names only, so a restart does not forget which button is which. A shop with no past rows still uses the keyword list, a category name in the mail, and the one-time lookup above. When a shop that had one keyword is later used for a second category, that keyword is turned off. The next charge asks instead of picking the old category. Checking past rows happens once, when that purchase mail is categorised. It is not a background check and it is not repeated on a timer. If that read fails, the bot logs the problem and uses the usual keyword and lookup path. The purchase is still logged.

Channel rules are the same as a typed card expense. Foodpanda-style delivery is Online. A restaurant is PayWave. If the card has only one channel that is not All, that channel is used. If it has both and the shop is neither, the row is still logged and the channel is left blank. Telegram shows All for that blank channel. You can set the channel afterwards on the dashboard.

After a purchase is written, Telegram gets the usual logged message, with the amount, shop, category, card, and channel. Reply `delete` to that logged message and the bot deletes that row immediately and tells you what was removed. If you reply `delete` to a message that has no entry id, the bot asks you to reply to the logged message. A delete that is not a reply still asks you to confirm first. A typed expense, a dashboard box expense, a screenshot, or a voice note that matches a row already logged still asks you to confirm or cancel. Reply `cancel` and the new row is not logged. A bank email is logged straight away, unless it is a second copy of the same alert. The mail’s own marker in Bot State is what stops the same Gmail message from being written twice. A second forwarded copy of the same alert is skipped, except a UOB card alert, which asks in Telegram because that mail has no bank time. Reply to that question with `log it` to log that payment, or `skip` to leave it.

The first time email logging starts, or if mail piled up while it was paused, the bot asks before logging that pile. Reply `log email backlog` to log it, or `skip email backlog` to leave it. That command logs each saved message once, then says the pile is finished. It does not look for other mail. If the saved list cannot be read, Telegram says nothing was logged and the list stays. If something else stops the command, Telegram says the pile was not logged. A Google Sheets read limit gets a sentence too, on that command and on a new mail tap. If that limit happens before any mail is opened, Telegram says the sheet limit stopped the tap before a mail was opened. If the sheet connection fails before any mail is opened, Telegram says the sheet connection failed and the bot will try again. If a specific mail was being opened, Telegram says that mail was not logged, or that the sheet limit stopped it from logging that mail. Google retries a failed tap many times a second, so the same failure sentence is sent once until a tap succeeds. A later failure can be said again after that. The bot does not wait before the next tap. Each tap still tries to log immediately. That memory is only the sentences already sent. It has no timer. A successful tap forgets them, and restarting the bot forgets them too. Mail on the tap that arrives is logged then. A missing message is skipped, and the rest of that batch still logs. `pause email` tells Gmail to stop tapping. Mail already in the mailbox stays, and rows already in the sheet stay. `resume email` starts the tap again.

The dashboard, Telegram, and email can talk to the sheet at the same time. Each one keeps its own sheet connection. The connection is built the first time that part needs the sheet. A web request drops its connection when the request finishes. Telegram keeps its connection until the bot restarts. There is no timer and no command to drop a connection. The bot remembers sheet tab ids, and the latest Bot State rows, after the first successful read. Those saved rows and tab ids are shared. Updating them takes a short lock, and the lock is released before the sheet call itself. A later read of the same tab uses that memory instead of asking Google for the whole spreadsheet again. Writing a Bot State value forgets the saved rows for that tab, and the next read loads them again. Creating a tab reloads the tab ids. This memory has no timer. Restarting the bot clears it. A hand edit on the Bot State tab is not seen until the next Bot State write or a restart.

Each handled mail also adds one row to a hidden sheet tab named `Eval Log`. The row has the Singapore date, the Gmail message id, the sender, the first 150 characters of the subject, whether it was logged, a short reason, the entry id when a row was logged, and, for an email purchase, the first category, where that category came from, and the current category. A reversal that removed the original charge is saved as handled, so the Eval percent counts it. A row saved earlier with the reason `reversal` and a not-logged result is changed to handled when the bot starts and when Eval is read. A row saved as `reversal_missing` is left not logged. The mail body is not stored there, and neither is a card number. The tab is created the first time a mail is handled, and it is hidden. If that write fails, the problem is written to the bot log and the expense is still saved. There is no daily job that scans the mailbox for Eval. Changing a category later, in Telegram or on the dashboard, updates the current category on that same Eval Log row. The first choice on a blank category fills both category columns, so it is not counted as a later change. If that update fails, the expense change is already saved. An Eval Log write refreshes an open dashboard the same way a saved expense does. That uses the refresh the page already has. It does not add a timer.

If Google rejects the Gmail sign-in, the bot sends one Telegram message to the same chat as the other email notes: `Gmail reading has stopped. You need to sign in again.` That send is written in Bot State before the message goes out, so a restart does not send it again. There is no timer and no second copy. The next Gmail read that succeeds clears the marker, and a later rejection can send the note again. Asking Gmail to stop tapping does not clear it. If Bot State cannot store the marker, the message is not sent and the next rejection tries again. If the message does not leave the process, the marker is cleared so the next rejection can try. A message that was waiting because Telegram was not ready yet is dropped if a Gmail read succeeds first. The chat and the dashboard keep working. Pause still saves the pause, and that rejection does not add a second sentence. Resume and the mail commands do not add a second sentence either.

Once a day, while email logging is on and not paused, the bot renews the tap. Google stops tapping after 7 days, which is why this daily job exists. The job only renews the tap. It does not read the mailbox when there is nothing new. It does not run when email logging is off, and it does not run while email is paused, because renewing while paused would turn the tap back on. You turn the whole thing off with `pause email` or by setting `EMAIL_LOGGING_ENABLED` to false. There is no separate switch for only the daily renewal.

`GMAIL_PUBSUB_AUDIENCE` is the address Google uses for the tap. If you leave it blank, the bot uses `DASHBOARD_PUBLIC_URL` with `/gmail/push` on the end. If both are blank, the bot still starts, and taps are refused until one of them is set.

## Telegram Usage

Send expenses in natural text:

```text
dinner 60
lunch 20 USD
ntuc 82.30
singtel 45
uniqlo 120
food 60 yesterday
groceries 45 2026-05-18
food 60 19th May
food 60 May 19
food 60 19/5
snacks 4.50
groceries 63 and 15.20
```

`groceries 63 and 15.20` logs two separate grocery rows for today. This is not bill splitting; it is just a quick way to enter multiple separate expenses under the same category.

If a message has a date and some words but no amount, the bot names what it found and asks you to send it again with the amount. The year is the current year. In 2026, `coffee 5 Nov` gets: `I found coffee on 5 Nov 2026, but the amount is missing. Send it again with the amount, for example: coffee 6 5 Nov.` A greeting such as `hello`, and a date on its own such as `5 Nov`, stay quiet. The same reply is used in the dashboard expense box.

After a normal expense has a category, the bot asks which payment method was used. It only shows methods owned by the person who sent the expense. The expense is saved after a payment button is tapped. Income and fixed expenses do not ask for a payment method.

If a message contains `claim`, `claimable`, `reimbursable`, `card only`, or `not expense`, the bot treats it as card-limit-only spend. It asks for payment method, saves the row in `Card Usage`, and does not add it to `Raw Expenses` or `Monthly Summary`. Those words only work before the row is saved. After it is saved, use Claim inside Fix tagging on the dashboard.

```text
120 doctor claim
80 dental claimable
card only 45 medical
60 reimbursable healthcare
```

You can also upload a receipt, payment, or banking screenshot if `OPENAI_API_KEY` is configured. The bot will extract the likely expense and ask for confirmation before logging it.

You can also send a voice note if `OPENAI_API_KEY` is configured. The bot will transcribe it, extract the likely expense, and ask for confirmation before logging it.

You can also send multiple entries for the same date:

```text
19th May
Food 60
groceries 50
personal care 20
```

The first line can be a standalone date. Every expense line below it inherits that date:

```text
29th May
coffee 8.39
lunch 27.50
breakfast 8.60
```

Or one dated expense per line:

```text
19th May food 20.62
17th May food 22.54
16th May 25.18 food
14th May 24.10 food
```

Or one undated expense per line. These default to today:

```text
Dinner 83.93
Dessert 22.54
```

Each line is logged as its own row. The bot uses your category keywords to decide the category, so words like `dessert` only work when they are included in your private category config.

Commands:

- `/help` - show usage guide
- `/start` - show bot help
- `/whoami` - show your Telegram numeric user ID for setup
- `/pending` - show entries needing confirmation
- `/summary` - show this month's checkpoint summary
- `/cards` or `/cardlimits` - show your current card spending and limits
- `/cards last month` - show your previous card cycle
- `/cards July 2026` - show the card cycle containing that month
- `/confirm <pending_id> <category>` - confirm a pending entry
- `/undo` - delete your latest logged row from Google Sheets
- `/fixed` - preview active fixed expenses
- `/confirmfixed` - review active fixed expenses before adding them
- `/categories` - show available categories
- `/category` - same as `/categories`
- `/refreshcategories` - reload `Categories` and `Category Keywords` from Google Sheets after you edit them
- `/refreshpayments` or `/refreshpayment` - reload `Payment Methods` and `Card Limits` from Google Sheets after you edit them
- `/dashboard` - open the private household dashboard

Plain-language shortcuts:

- `help`
- `commands`
- `undo last`
- `delete last`
- `delete e1a2b3`
- reply `delete` to the logged message that shows `[e1a2b3]`
- `confirm abc123`
- `confirm abc123 as Food`
- `confirm abc123 as Food on 2026-05-19`
- `confirm 2`
- `confirm 2 as Gifts`
- `gift`
- `change to Travel`
- `change category to Travel`
- `change amount to 23.20`
- `change card to Sample Visa`
- `change channel to Online`
- `change spend date to 21 May`
- `summary`
- `summary this month`
- `summary last month`
- `card summary`
- `card summary last month`
- `cards last cycle`
- `card summary july 2026`
- `card limits`
- `credit card limits`
- `food for june`
- `shopping from may to july`
- `all shopping for july`
- `expenses on 12 July`
- `25th July entry`
- `spend on 25th June`
- `expenses between 10-12 July`
- `expenses from 11 till 14 July`
- `confirm fixed`
- `confirm fixed last month`
- `confirm fixed May 2026`
- `pause email`
- `resume email`
- `log email backlog`
- `skip email backlog`

With `OPENAI_API_KEY` configured, natural language actions also work:

- `delete the $15 food expense on 16th May`
- `how much was dinner last Friday?`
- `change the 13th May shopping amount from 200 to 180`
- `change date to yesterday` for pending screenshot/voice items
- `confirm all` for pending screenshot/voice items
- `confirm 1 and 3` to log only selected pending screenshot/voice items and discard the rest

The bot still validates actions against real `Entry ID` rows in Google Sheets before deleting or editing.

Delete requests ask for confirmation before removing a row. Reply `yes` to delete, or `cancel`.

A correction to the category, amount, card, or payment channel of your latest logged row updates the Google Sheet immediately. There is no extra confirmation. The same four corrections on the dashboard do the same thing. `change to Travel`, `change it to Travel`, and `change category to Travel` are still the category shortcut. `change amount to 23.20`, `change card to Sample Visa`, and `change channel to Online` work the same way. Payment owner follows the card. Logged by does not change. Income has no card. Card-only spend has no expense category. If the card has only one channel that is not All, that channel is used. If it has no channel choice, the bot does not invent one.

Other edits, such as a date change, still ask for confirmation before the row changes. If a date edit needs the new date, the bot remembers the matched row while it waits for your next reply, such as `30 June 2026`. Reply `cancel` to discard that date change. This temporary state is cleared after the confirmation prompt or a Railway restart. Reply `yes` to the before/after confirmation to update the row.

If the bot asks for a missing category on a normal typed expense, reply with the category name. For example, if the bot asks about `durian 12`, replying `Food` logs it immediately.

For a generic entry such as `income 15 June 2026 15020.33`, the bot shows the active income categories as buttons. The amount and date are preserved, and selecting a button logs the income immediately. These pending buttons use temporary process memory and stop working if Railway restarts before a selection is made.

When a typed expense, a dashboard box expense, a screenshot, or a voice note has the same date, amount, and category as an existing confirmed expense, the bot flags it as a possible duplicate. Reply `confirm` to log it anyway, or `cancel` to discard the new duplicate attempt. A bank email is not held for that check. It is logged straight away. The same Gmail message is still logged only once, because the bot remembers that message id. A mail that was already waiting on `confirm` still accepts that reply.

Screenshot and voice-note entries stay pending until you confirm them. If you change a pending screenshot or voice-note item, for example `change 3 to Groceries and change 5 to Food`, the bot updates the pending list and asks you to confirm again.

When pending screenshot or voice-note expenses exist, the bot blocks new expense logging and asks you to decide on the visible pending list first. Use `confirm all` to log all visible pending items, `confirm 1 and 3` to log only selected items and discard the rest, or `cancel` to discard the visible pending list.

Plain `yes` does not confirm a pending screenshot or voice-note batch. It is reserved for delete/edit confirmation prompts.

When a new screenshot or voice note creates a pending list, plain replies like `confirm` and `confirm all` apply to the latest pending list only. Older pending items can still be handled by their specific pending IDs.

Duplicate checks use Google Sheets as the source of truth, plus a one-minute in-memory safety window for entries that were just logged but may not be visible in a read-back yet.

If a duplicate is found while confirming a pending list, the bot stops at the first duplicate instead of continuing through the batch. Reply `confirm` to log that duplicate anyway, or `cancel` to skip it and continue deciding on the remaining pending items.

### Card Summary

Use `card summary`, `card limits`, `/cards`, or `/cardlimits` to see only your own active credit cards. Capped cards are grouped under `Capped:` and uncapped cards under `Uncapped:`. Cards with one limit show card, spend, cap, and percentage on one line. Cards with multiple limits show their category lines below the card name. Card-cycle dates are used for calculation but omitted from the message.

Use `card summary last month`, `cards last cycle`, or `card limits previous month` to see the previous card cycle. For cards using a billing-cycle reset day, this means the previous billing cycle, not the previous calendar month. For cards using `Calendar`, it naturally means the previous calendar month.

You can also ask for a specific month or date, for example `card summary July 2026`, `card limits 2026-07`, or `cards 11 Aug`. The bot calculates the card cycle that contains that month or date.

A purchase that mentions a card is still logged as an expense when it has an amount and is not asking for a summary. `cash card top up 100 25th nov transport` is an expense. `card summary`, `card spending`, and `my cards last month` are still the card summary. The summary words are summary, limit, spend, and spending. Those are checked before any number, so `card summary july 2026` stays a summary.

To split one card into sub-limits, add multiple active rows in `Card Limits` for the same `Payment Method` and `Owner`, using different categories, payment channels, or both.

The cap marker is green below 60%, yellow from 60% to 79%, orange from 80% to 94%, and red at 95% or more.

### Personal Expense History

These requests show only normal expenses logged by the person asking. They exclude income and fixed expenses.

```text
expenses on 12 July
25th July entry
spend on 25th June
25th June spending
expenses between 10-12 July
expenses from 10 July to 12 July
expenses from 11 till 14 July
what did I key in on 12 July
```

If the bot sees a history-style request but cannot understand the date, it replies with examples instead of silently ignoring the message.

### Category Breakdown

Use category breakdown requests to list the entries inside a category and show a total. Normal categories show entries from both people and include who logged each row. `shopping` defaults to the requester's own shopping category; use `all shopping` to combine both shopping categories.

```text
food for june
groceries for july
shopping from may to july
all shopping for july
category spending baby for june
```

## Monthly Automation

If Railway is running and `TELEGRAM_CHAT_ID` is set:

- On the last day of the month at 9am Singapore time, the bot sends a fixed expenses review list.
- Reply `confirm fixed`, `confirmed fixed`, or `confirm` to add the reviewed fixed expenses to `Raw Expenses`.
- Fixed expenses are dated on the last day of that month.
- On the 1st of each month, the bot refreshes `Monthly Summary` and sends last month's recap to the household chat. The bot already checks once a minute. The first check at or after 9am Singapore time sends the recap if Bot State does not say it was sent. If the bot was down at 9am, it still sends later that same day. It does not send before 9am, and it does not send on the 2nd. This is not a new timer.
- The recap is one message. It shows the month, the amount spent, and the change from the month before. Then it shows income and net, one line per category with its change, and the five biggest purchases. Fixed expenses count. Income is not spending, including a refund or an incoming PayNow saved as `Income - misc`. Claimable card-only spend is not in it. A blank category shows as No category. It adds up the rows the same way the Month page does. When `DASHBOARD_PUBLIC_URL` is an https address, the message has an **Open dashboard** button.
- The recap is marked sent in Bot State only after Telegram accepts it. If the sheet read, the summary refresh, or Telegram fails, it is not marked. The next check a minute later tries again.
- `summary last month` shows the same recap whenever you ask. It does not mark anything sent. Plain `summary` and `summary this month` keep the plain format.
- The bot logs every active row shown in the fixed expenses review.
- Before writing fixed expenses for a month, the bot removes existing confirmed fixed rows for that same month, then writes the reviewed fixed rows again. This keeps the fixed audit trail clean.
- Fixed expense confirmation writes the reviewed fixed amounts into the matching month column in `Monthly Summary`.
- If the month column already exists, the reviewed amount replaces the Fixed rows for that category. An ordinary expense that uses the same category is added on top, whichever row was written first. The Month page and the Telegram summary add up the rows, so one fixed amount plus that expense is the same number there too.
- Fixed expenses are not handled with duplicate prompts. Repeated fixed rows for one category and month do not add together. The latest confirmed fixed amount is the one that counts, and expenses in that category are added to it.
- When someone uses a card that has a Limit Amount, the household chat can get a note that tags that card's owner. The totals match `card summary`, including claimable card spend. Summary colours stay the same. Green is under 60%, yellow is 60% to 79%, orange is 80% to 94%, and red is 95% or more. The note is separate from those colours, and the dashboard does not show it. A card with no limit, or a blank Limit Amount, stays quiet.
- The first time a limit on that card reaches 90% in its cycle, and it is still under 100%, the note says the card is at that percent of its limit and how much is used. An All limit looks like `Sample Visa is at 90% of its $100.00 limit. $90.00 is used in this cycle.` A category limit names the category, such as `its Groceries limit`. The note uses a limit this purchase counts toward. The real card name, percent, and amounts are used.
- After that first note, each later use that counts toward that limit sends again while that limit is above 90% and under 100%. That note includes the current percent and both amounts, such as `Sample Visa is at 95% of its limit. $95.00 of $100.00 is used in this cycle.`
- At 100% or over, the note changes. An All limit says the card has reached its limit and to use another card for the next purchase. A category limit names the category in that same sentence. That note is sent on the purchase that crosses 100%, and on each later use that counts toward that limit while it stays there. The 9am check does not send these notes.
- Bot State remembers each purchase that already produced a note, so a restart does not send it twice. It also remembers that the first 90% note for that limit and cycle was sent. The tag uses every Telegram user id configured for that person. If none is configured, the message still says their name. Amounts show cents.

You can manually start a fixed expense review for a specific month:

```text
confirm fixed May 2026
confirm fixed last month
```

Before confirming, you can edit amounts using the category names shown in the list:

```text
change income tax andy to 30 and change property tax hillview to 10
```

Unique shortened names also work. For example, `change example provider to 64.02` can match `Bills (Example Provider)`. If a shortened name matches more than one fixed category, the bot asks you to use a more specific name instead of guessing.

The bot shows the full fixed expense list again after edits. Once you reply `confirm fixed`, `confirmed fixed`, or `confirm`, the rows are added to `Raw Expenses` for audit trail and the reviewed fixed values are written directly into `Monthly Summary`.

## Notes

- Shopping can be logged into sender-specific shopping categories based on your category config.
- Priority keywords and aliases come from your category config.
- A clear list of amounts under one category, such as `groceries 63 and 15.20`, logs as separate expense rows.
- Multiple undated expense lines default to today's date.
- Category changes should be made in the `Categories` and `Category Keywords` Google Sheet tabs. After editing those tabs, send `/refreshcategories` in Telegram so the running Railway bot reloads the latest sheet values.
- Payment methods and limits should be changed in `Payment Methods` and `Card Limits`. After editing either tab, send `/refreshpayments` or `/refreshpayment` to load the change immediately. Otherwise, the bot keeps the current payment configuration for up to one minute after a read.
- Card sub-limits are configured by adding multiple `Card Limits` rows for the same owner/card. Each row tracks spending by category, payment channel, or both within the card cycle.
- Each person sees their own active payment methods first. The partner-card button opens the other person's active credit cards. Choosing a partner's card changes `Payment Owner`, but does not change `Logged By` or the expense category.
- Claimable or card-only spend goes to `Card Usage`, not `Raw Expenses`. Manually deleting a `Card Usage` row removes it from future card summary calculations.
- Payment selection is temporary while the bot is running. If Railway restarts before you tap a payment button, resend the expense instead of assuming it was logged.
- Follow-up replies can update pending entries, for example `gift` or `confirm 2 as Gifts`.
- `change spend date to 21 May` updates the latest logged expense for that sender.
- `change to Travel`, `change amount to 23.20`, `change card to Sample Visa`, and `change channel to Online` update the latest logged row for that sender immediately.
- A bare entry ID like `1d9c9a` opens the delete confirmation for that expense, so it will not be mistaken for a $9 expense.
- Telegram summaries and the `Monthly Summary` tab are recalculated from `Raw Expenses`.
- If a wrong month appears in `Monthly Summary`, correct the relevant `Date` and `Month` cells in `Raw Expenses`, then let the bot refresh the summary.
- Do not commit `.env` or your Google service account JSON file to GitHub.

## Privacy And Security

This bot handles personal finance data. Before making a fork public or inviting other users, review:

- [SECURITY.md](SECURITY.md)
- [PRIVACY.md](PRIVACY.md)

Keep the bot in a private Telegram chat, configure only trusted Telegram user IDs, and avoid sending unnecessary sensitive details such as full card numbers or bank account numbers.

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).
