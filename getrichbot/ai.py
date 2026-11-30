from __future__ import annotations

import base64
import logging
from datetime import date
from typing import Literal

LOGGER = logging.getLogger(__name__)

from pydantic import BaseModel, Field

from getrichbot.categories import ALL_CATEGORIES, SHOPPING_CATEGORIES, category_guidance_text
from getrichbot.models import ExpenseRecord


class EntryUpdate(BaseModel):
    entry_id: str
    amount: float | None = None
    category: str | None = None
    date: str | None = Field(default=None, description="YYYY-MM-DD if changing the expense date")
    description: str | None = None


class ExpenseIntent(BaseModel):
    action: Literal["delete", "edit", "answer", "clarify", "ignore"]
    entry_ids: list[str] = Field(default_factory=list)
    updates: list[EntryUpdate] = Field(default_factory=list)
    answer: str | None = None
    clarification_question: str | None = None
    clarification_entry_id: str | None = Field(default=None, description="Entry ID the clarification is about, if exactly one existing entry was identified")
    clarification_field: Literal["date", "amount", "category", "description"] | None = Field(default=None, description="The missing edit value being requested")


class ExtractedExpense(BaseModel):
    amount: float | None = None
    category: str | None = None
    description: str | None = None
    date: str | None = Field(default=None, description="YYYY-MM-DD expense date if visible or inferable")
    confidence: float = Field(default=0, ge=0, le=1)


class ExpenseExtractionResult(BaseModel):
    found_expenses: bool
    expenses: list[ExtractedExpense] = Field(default_factory=list)
    clarification_question: str | None = None


class PendingInstruction(BaseModel):
    action: Literal["confirm_some", "update_some", "confirm_and_update", "clarify", "ignore"]
    confirm_positions: list[int] = Field(default_factory=list, description="1-based positions to confirm")
    update_positions: list[int] = Field(default_factory=list, description="1-based positions to update")
    category: str | None = None
    date: str | None = Field(default=None, description="YYYY-MM-DD date to apply")
    clarification_question: str | None = None


class AIInterpreter:
    def __init__(self, api_key: str, model: str):
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, timeout=45, max_retries=0)
        self.model = model

    def interpret(self, message: str, records: list[ExpenseRecord], today: date, logged_by: str) -> ExpenseIntent:
        record_text = "\n".join(record.compact() for record in records[-80:]) or "No expense rows available."
        category_text = "\n".join(f"- {category}" for category in ALL_CATEGORIES)
        system = (
            "You help operate a household expense Google Sheet from Telegram messages. "
            "Return only a structured action. Use only entry IDs that appear in the provided rows. "
            "For delete/edit, choose the best matching existing row. If multiple rows match and the user did not specify enough detail, ask for clarification. "
            "When one existing entry is identified for an edit but the user has not supplied a required new value, "
            "return action 'clarify', include that entry in clarification_entry_id and entry_ids, and set clarification_field "
            "to the missing value. "
            "For questions, answer from the provided rows only. If the answer is not in the rows, say you cannot find it. "
            "Do not invent expenses or entry IDs. Categories must match the allowed categories exactly. "
            + category_guidance_text()
        )
        user = (
            f"Today is {today.isoformat()} in Singapore. Telegram sender is {logged_by}.\n\n"
            f"Allowed categories:\n{category_text}\n\n"
            f"Recent expense rows:\n{record_text}\n\n"
            f"User message:\n{message}"
        )

        response = self.client.responses.parse(
            model=self.model,
            input=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            text_format=ExpenseIntent,
        )
        return response.output_parsed

    def extract_from_text(self, text: str, today: date, logged_by: str) -> ExpenseExtractionResult:
        category_text = "\n".join(f"- {category}" for category in ALL_CATEGORIES)
        shopping_text = _shopping_guidance()
        system = (
            "Extract household expenses from a short natural language message. "
            "Understand amounts written as words, including Singapore-style phrases like 'eighteen fifty dollars' meaning 18.50. "
            "Return one or more expenses. Use only allowed categories exactly. "
            f"{shopping_text} "
            "If a message gives one clear category with multiple listed amounts, such as 'groceries 63 and 15.2', return separate expenses with the same category. "
            "Resolve relative dates like yesterday using the provided current date. "
            "If a date appears once in a sentence with multiple expenses and later expenses do not have their own explicit date, "
            "apply that same date to all expenses in the sentence. "
            + category_guidance_text()
        )
        user = (
            f"Today is {today.isoformat()} in Singapore. Telegram sender is {logged_by}.\n\n"
            f"Allowed categories:\n{category_text}\n\n"
            f"Message:\n{text}"
        )
        response = self.client.responses.parse(
            model=self.model,
            input=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            text_format=ExpenseExtractionResult,
        )
        return response.output_parsed

    def interpret_pending_instruction(self, message: str, pending_lines: list[str], today: date) -> PendingInstruction:
        system = (
            "Interpret a user's instruction about pending extracted expenses. "
            "Positions are 1-based in the order shown. "
            "For phrases like 'first entry', use position 1; 'second one' position 2; 'last' means the final position. "
            "If the user says confirm all, set confirm_positions to all positions. "
            "If the user says change/update an entry, set update_positions and the new category and/or date. "
            "If the user combines instructions, return confirm_and_update. "
            "Use YYYY-MM-DD dates, resolving relative dates from today's date. "
            + category_guidance_text()
        )
        user = (
            f"Today is {today.isoformat()}.\n\n"
            "Pending expenses:\n"
            + "\n".join(pending_lines)
            + f"\n\nUser message:\n{message}"
        )
        response = self.client.responses.parse(
            model=self.model,
            input=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            text_format=PendingInstruction,
        )
        return response.output_parsed

    def extract_from_image(
        self,
        image_bytes: bytes,
        mime_type: str,
        today: date,
        logged_by: str,
    ) -> ExpenseExtractionResult:
        encoded = base64.b64encode(image_bytes).decode("ascii")
        category_text = "\n".join(f"- {category}" for category in ALL_CATEGORIES)
        shopping_text = _shopping_guidance()
        system = (
            "Extract all visible household expenses from a receipt, payment, or banking screenshot. "
            "Return structured data only. If there are multiple transactions, return all of them as separate expenses. "
            "If an amount or merchant is unclear, skip that row or ask a short clarification question. "
            "Use only the allowed categories exactly. "
            f"{shopping_text} If date is not visible, use today's date. "
            "If a weekday is shown without a full date, infer the most recent past matching weekday from today's date. "
            "For numeric dates like 12/5/26, interpret as DD/MM/YY for Singapore unless other context is obvious. "
            + category_guidance_text()
        )
        user = (
            f"Today is {today.isoformat()} in Singapore. Telegram sender is {logged_by}.\n\n"
            f"Allowed categories:\n{category_text}"
        )
        response = self.client.responses.parse(
            model=self.model,
            input=[
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": user},
                        {
                            "type": "input_image",
                            "image_url": f"data:{mime_type};base64,{encoded}",
                            "detail": "low",
                        },
                    ],
                },
            ],
            max_output_tokens=900,
            store=False,
            text_format=ExpenseExtractionResult,
        )
        return response.output_parsed

    def read_unlogged_mail(self, mail_text: str, categories: tuple[str, ...]) -> dict:
        """One structured read of a mail the rules did not log.

        ``mail_text`` must already have card numbers masked and email addresses
        removed. The model name is the one this interpreter was given.
        """
        names = tuple(category for category in categories if category)
        category_text = "\n".join(f"- {category}" for category in names) or "- (none)"
        system = (
            "You explain one bank email that was not logged. Use only the mail text. "
            "Do not invent an amount, a date, a shop, a card, or a category. "
            "The category must be copied from the allowed list or left blank. "
            "Never include an email address or a full card number. "
            "card_last4 is only the last 4 digits."
        )
        user = (
            f"Allowed categories:\n{category_text}\n\n"
            f"Mail:\n{mail_text}"
        )
        response = self.client.responses.parse(
            model=self.model,
            input=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            store=False,
            text_format=UnloggedMailRead,
        )
        parsed = response.output_parsed
        if parsed is None:
            raise RuntimeError("The model returned nothing.")
        return {
            "what_went_wrong": parsed.what_went_wrong,
            "amount": parsed.amount,
            "currency": parsed.currency,
            "expense_date": parsed.expense_date,
            "shop": parsed.shop,
            "card_last4": parsed.card_last4,
            "category": parsed.category,
            "confidence": parsed.confidence,
        }

    def transcribe_audio(self, audio_bytes: bytes, filename: str = "voice.ogg") -> str:
        response = self.client.audio.transcriptions.create(
            model="gpt-4o-mini-transcribe",
            file=(filename, audio_bytes),
        )
        return response.text.strip()


class UnloggedMailRead(BaseModel):
    what_went_wrong: str = Field(default="", description="Plain words. No email address and no full card number.")
    amount: str = Field(default="", description="Amount digits as written, such as 26.70. Empty if none is visible.")
    currency: str = Field(default="", description="SGD, USD, or another currency code. Empty if none is visible.")
    expense_date: str = Field(default="", description="YYYY-MM-DD if a purchase date is visible. Empty if not.")
    shop: str = Field(default="", description="Shop name. Empty if none is visible.")
    card_last4: str = Field(default="", description="Exactly 4 digits if a card last 4 is visible. Empty if not.")
    category: str = Field(default="", description="One allowed category, copied exactly, or empty.")
    confidence: float = Field(default=0, ge=0, le=1)


class ShopCategoryPick(BaseModel):
    category: str = ""


def pick_existing_category(
    shop: str,
    description: str,
    categories: tuple[str, ...],
    api_key: str | None,
    model: str,
) -> str | None:
    """Ask the configured model to pick one existing category.

    The prompt is the shop name, Exa's short description, and the category
    list. The amount, the card, the last 4 digits, and the email are not sent.
    """
    key = (api_key or "").strip()
    names = tuple(category for category in categories if category)
    if not key or not description.strip() or not names or not model:
        return None
    from openai import OpenAI

    category_text = "\n".join(f"- {category}" for category in names)
    system = (
        "Pick one category for a shop. Return the category name exactly as written, "
        "or leave it blank if none fits. Do not invent a category."
    )
    user = f"Shop: {shop}\nDescription: {description}\nCategories:\n{category_text}"
    try:
        client = OpenAI(api_key=key, timeout=45, max_retries=0)
        response = client.responses.parse(
            model=model,
            input=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            text_format=ShopCategoryPick,
        )
    except Exception:
        LOGGER.exception("Shop category model failed. The purchase is still logged with a blank category.")
        return None
    parsed = response.output_parsed
    if parsed is None:
        return None
    return parsed.category


def _shopping_guidance() -> str:
    me_category = SHOPPING_CATEGORIES.get("me")
    wife_category = SHOPPING_CATEGORIES.get("wife")
    if me_category and wife_category:
        return f"For shopping, use the sender's shopping category: {me_category} for Me, {wife_category} for My wife."
    if me_category:
        return f"For shopping from Me, use {me_category}."
    if wife_category:
        return f"For shopping from My wife, use {wife_category}."
    return "For shopping, use the most relevant allowed shopping category."
