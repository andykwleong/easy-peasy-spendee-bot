# Eval

Eval shows three scores for the open month: the share of mail that was logged, the share of email purchases that kept the category they were logged with, and the share of group notes Telegram accepted.

## Sub-features

- `eval-open` opens Eval from the section navigation, after Month.
- `eval-email` shows 50% of the September mail logged, with Quiet note above Earlier mail.
- `eval-category` shows 50% of the email purchases unchanged, and names the one that changed.
- `eval-group` shows 50% of the group notes sent, and names the one Telegram did not accept.
- `eval-period` shows the same three scores on All time.

## How to get to it (user POV)

- Sign in to the dashboard and choose `Eval`.
- There is no Telegram command for this tab.

## Driving it with verify-dashboard

Preconditions:

- A fresh `launch` and a passing `doctor`.
- The browser is open and signed in as Alex.
- No category edit has been saved in this process.

- **Open Eval.** Choose `Eval`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Eval" --wait-text "Email successfully logged"`. The heading is `Eval`.
- **Read September.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "Email successfully logged" --contains "50%" --contains "logged" --contains "2 logged" --contains "2 not logged" --contains "Quiet note" --contains "Earlier mail" --contains "No amount" --contains "Categories successfully matched" --contains "50%" --contains "unchanged after logging" --contains "1 left as logged" --contains "1 changed later" --contains "Sample market: Groceries, then Food" --contains "Telegram message successfully sent" --contains "sent" --contains "1 sent" --contains "1 not sent" --contains 'Sample market · $12.40' --contains "September 2026" --contains "All time" --absent "Reading that mail" --absent "Telegram did not accept the group note"`. The open month is September 2026. The mail body and the failed group note are closed. Quiet note is above Earlier mail. Earlier mail was written first in the sheet and has the later date.
- **Capture the scores.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-screenshot --path .cursor/skills/verify-getrichbot/artifacts/eval/september.png` and `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-snapshot --aria --path .cursor/skills/verify-getrichbot/artifacts/eval/september.aria.txt`.
- **All time.** Choose `All time`. Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "All time" --wait-text "50%"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "50%" --contains "2 logged" --contains "2 not logged" --contains "1 changed later" --contains "1 not sent"`. The same four rows are in the only month, so the scores stay. Quiet note stays above Earlier mail.
- **Mail body.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Quiet note" --wait-text "SGD 23.20 at SAMPLE SHOP"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "No amount was found in this mail." --contains "SGD 23.20 at SAMPLE SHOP" --contains "Show full email" --contains "Fix it in Cursor" --absent "Thank you for banking" --absent "Forwarded message" --absent "/poteto-mode" --absent "Reading that mail"`. The reason sits above the purchase line. The footer and the forwarding header are hidden. Fix it in Cursor is closed. If that purchase line would sit below the window, the page moves the open card up under the top bar. There is no timer. Closing the card does not move the page.
- **Full email.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Show full email" --wait-text "Thank you for banking"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "Forwarded message" --contains "Thank you for banking" --contains "Hide full email"`. The untrimmed sample is in a scrolling box. The short view has no height cap.
- **Cursor prompt.** Run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-click --role button --name "Fix it in Cursor" --wait-text "Hide the Cursor prompt"`. Then run `python3 .cursor/skills/verify-getrichbot/scripts/verify_dashboard.py browser-expect --contains "Copy" --contains "Hide the Cursor prompt" --absent "Fix it in Cursor"`. The copy box was closed until this tap. The prompt text sits in that box.

## Gotchas

- The three scores come from the verification Eval Log and the two group-note marks. They are not the household sheet. Cleanup drops them.
- 50% is 2 logged mails out of 4. 50% unchanged is 1 of 2 email purchases. 50% sent is 1 of 2 group notes.
- The mail that was not logged is `Quiet note` and `Earlier mail`, both reason `No amount`. Quiet note is the newest sheet row, so it is listed first. Earlier mail is the oldest sheet row and is dated 25 Sep 2026, later than Quiet note. The list is not sorted by that date. The purchase that changed is Sample market, from Groceries to Food. The group note that failed is Sample market.
- Tapping Quiet note reads one sample mail kept in this process. It does not open Gmail. The purchase line is `SGD 23.20 at SAMPLE SHOP`. The forwarding header and the footer stay hidden until Show full email. The sample is not written to a sheet. Tapping Earlier mail has no sample, so that rectangle says the mail could not be read.
- Saving a new category on Recent can change the category score. Launch again before this recipe if a category was saved.
