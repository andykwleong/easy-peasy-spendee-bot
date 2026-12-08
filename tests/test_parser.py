import unittest
from datetime import date
from decimal import Decimal

from getrichbot import categories
from getrichbot.categories import CATEGORY_ALIASES, SHOPPING_CATEGORIES, configure_category_config
from getrichbot.parser import extract_standalone_date, parse_expense, parse_expenses


def _category_snapshot() -> dict:
    return {
        "variable_categories": list(categories.VARIABLE_CATEGORIES),
        "fixed_categories": list(categories.FIXED_CATEGORIES),
        "category_keywords": {key: list(value) for key, value in categories.CATEGORY_KEYWORDS.items()},
        "priority_keywords": [
            {"category": category, "keywords": list(keywords)}
            for category, keywords in categories.BILL_PRIORITY_KEYWORDS
        ],
        "shopping_keywords": list(categories.SHOPPING_KEYWORDS),
        "shopping_categories": dict(categories.SHOPPING_CATEGORIES),
        "category_aliases": dict(categories.CATEGORY_ALIASES),
        "source": "test",
    }


def _with_sample_categories(base: dict) -> dict:
    variable_categories = list(base["variable_categories"])
    for category in ("Bills (Electricity)", "Shopping - Me", "Shopping - My wife"):
        if category not in variable_categories:
            variable_categories.append(category)

    category_keywords = {key: list(value) for key, value in base["category_keywords"].items()}
    food_keywords = list(category_keywords.get("Food", []))
    if "snacks" not in food_keywords:
        food_keywords.append("snacks")
    category_keywords["Food"] = food_keywords
    grocery_keywords = list(category_keywords.get("Groceries", []))
    if "ntuc" not in grocery_keywords:
        grocery_keywords.append("ntuc")
    category_keywords["Groceries"] = grocery_keywords

    shopping_keywords = list(base["shopping_keywords"])
    if "uniqlo" not in shopping_keywords:
        shopping_keywords.append("uniqlo")

    electricity_words = {"electricity", "electricity bill", "electricity bills"}
    priority_keywords = []
    for item in base["priority_keywords"]:
        kept = [word for word in item["keywords"] if word.casefold() not in electricity_words]
        if kept:
            priority_keywords.append({"category": item["category"], "keywords": kept})
    priority_keywords.insert(
        0,
        {"category": "Bills (Electricity)", "keywords": ["electricity bills", "electricity bill", "electricity"]},
    )

    category_aliases = dict(base["category_aliases"])
    category_aliases["electricity"] = "Bills (Electricity)"
    category_aliases["electricity bill"] = "Bills (Electricity)"
    category_aliases["electricity bills"] = "Bills (Electricity)"

    return {
        **base,
        "variable_categories": variable_categories,
        "category_keywords": category_keywords,
        "priority_keywords": priority_keywords,
        "shopping_keywords": shopping_keywords,
        "shopping_categories": {"me": "Shopping - Me", "wife": "Shopping - My wife"},
        "category_aliases": category_aliases,
        "source": "test",
    }


def _parser_category_config(base: dict) -> dict:
    config = _with_sample_categories(base)
    variable_categories = list(config["variable_categories"])
    for category in ("Income - A", "Income - FX", "Income - Misc"):
        if category not in variable_categories:
            variable_categories.append(category)

    category_keywords = {key: list(value) for key, value in config["category_keywords"].items()}
    food_keywords = list(category_keywords.get("Food", []))
    if "durian" not in food_keywords:
        food_keywords.append("durian")
    category_keywords["Food"] = food_keywords
    extra_keywords = {
        "Income - A": ["income a", "salary a"],
        "Income - FX": ["income fx", "salary fx"],
        "Income - Misc": ["dividend", "dividends", "sale proceed", "sales proceeds", "interest", "bonus"],
    }
    for category, words in extra_keywords.items():
        existing = list(category_keywords.get(category, []))
        for word in words:
            if word not in existing:
                existing.append(word)
        category_keywords[category] = existing

    category_aliases = dict(config["category_aliases"])
    category_aliases.update(
        {
            "income a": "Income - A",
            "salary a": "Income - A",
            "income fx": "Income - FX",
            "salary fx": "Income - FX",
            "dividend": "Income - Misc",
            "dividends": "Income - Misc",
            "sale proceed": "Income - Misc",
            "sales proceeds": "Income - Misc",
            "interest": "Income - Misc",
            "bonus": "Income - Misc",
        }
    )
    return {
        **config,
        "variable_categories": variable_categories,
        "category_keywords": category_keywords,
        "category_aliases": category_aliases,
    }


class TestParser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original_config = _category_snapshot()

    def setUp(self):
        configure_category_config(_parser_category_config(self.original_config))

    def tearDown(self):
        configure_category_config(self.original_config)

    def test_parse_food_expense(self):
        draft = parse_expense("dinner 60", "Me", "Me", "My wife")

        self.assertIsNotNone(draft)
        self.assertEqual(draft.amount, Decimal("60"))
        self.assertEqual(draft.category, "Food")
        self.assertEqual(draft.description, "dinner")

    def test_parse_snacks_as_food(self):
        draft = parse_expense("21 may snacks 4.5", "Me", "Me", "My wife", today=date(2026, 5, 22))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.amount, Decimal("4.5"))
        self.assertEqual(draft.category, "Food")
        self.assertEqual(draft.expense_date, date(2026, 5, 21))

    def test_parse_tea_as_food(self):
        draft = parse_expense("tea 3.5", "Me", "Me", "My wife", today=date(2026, 5, 22))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.category, "Food")

    def test_sheet_keyword_maps_durian_to_food(self):
        draft = parse_expense("durian 12", "Me", "Me", "My wife", today=date(2026, 6, 15))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.amount, Decimal("12"))
        self.assertEqual(draft.category, "Food")

    def test_parse_groceries_expense(self):
        draft = parse_expense("ntuc $82.30", "Me", "Me", "My wife")

        self.assertIsNotNone(draft)
        self.assertEqual(draft.amount, Decimal("82.30"))
        self.assertEqual(draft.category, "Groceries")

    def test_parse_income_categories(self):
        examples = {
            "income a 5000": "Income - A",
            "salary fx 7000": "Income - FX",
            "dividend 120": "Income - Misc",
            "dividends 120": "Income - Misc",
            "sales proceeds 800": "Income - Misc",
            "interest 30": "Income - Misc",
            "bonus 1000": "Income - Misc",
        }

        for text, expected_category in examples.items():
            with self.subTest(text=text):
                draft = parse_expense(text, "Me", "Me", "My wife", today=date(2026, 6, 2))
                self.assertIsNotNone(draft)
                self.assertEqual(draft.category, expected_category)

    def test_parse_same_category_multiple_amounts(self):
        drafts = parse_expenses("Groceries 63 and 15.2", "Me", "Me", "My wife", today=date(2026, 5, 24))

        self.assertEqual(len(drafts), 2)
        self.assertEqual([draft.amount for draft in drafts], [Decimal("63"), Decimal("15.2")])
        self.assertTrue(all(draft.category == "Groceries" for draft in drafts))
        self.assertTrue(all(draft.expense_date == date(2026, 5, 24) for draft in drafts))

    def test_does_not_split_count_and_amount(self):
        drafts = parse_expenses("dinner for 2 60", "Me", "Me", "My wife", today=date(2026, 5, 24))

        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0].amount, Decimal("60"))
        self.assertEqual(drafts[0].category, "Food")

    def test_date_is_removed_before_amount_selection(self):
        draft = parse_expense("30 gifts spent on 21 may", "Me", "Me", "My wife", today=date(2026, 5, 24))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.amount, Decimal("30"))
        self.assertEqual(draft.category, "Gifts")
        self.assertEqual(draft.expense_date, date(2026, 5, 21))

    def test_parse_shopping_for_me(self):
        draft = parse_expense("uniqlo 120", "Me", "Me", "My wife")

        self.assertIsNotNone(draft)
        self.assertEqual(draft.category, SHOPPING_CATEGORIES["me"])

    def test_parse_shopping_for_wife(self):
        draft = parse_expense("uniqlo 120", "My wife", "Me", "My wife")

        self.assertIsNotNone(draft)
        self.assertEqual(draft.category, SHOPPING_CATEGORIES["wife"])

    def test_baby_beats_shopping_keywords(self):
        draft = parse_expense("$80 baby shoes", "My wife", "Me", "My wife", today=date(2026, 5, 23))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.amount, Decimal("80"))
        self.assertEqual(draft.category, CATEGORY_ALIASES["baby"])

    def test_baby_beats_generic_bills(self):
        draft = parse_expense("$80 bills baby", "My wife", "Me", "My wife", today=date(2026, 5, 23))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.category, CATEGORY_ALIASES["baby"])

    def test_bills_keywords_map_to_specific_categories(self):
        examples = {
            "electricity bills 120": CATEGORY_ALIASES["electricity"],
            "insurance 300": CATEGORY_ALIASES["insurance"],
        }
        if "sp bills" in CATEGORY_ALIASES:
            examples["SP bills 120"] = CATEGORY_ALIASES["sp bills"]
        if "singtel" in CATEGORY_ALIASES:
            examples["singtel 80"] = CATEGORY_ALIASES["singtel"]
        if "ar;yn" in CATEGORY_ALIASES:
            examples["ar;yn 55"] = CATEGORY_ALIASES["ar;yn"]
        if "misc bills" in CATEGORY_ALIASES:
            examples["misc bills 10"] = CATEGORY_ALIASES["misc bills"]

        for text, expected_category in examples.items():
            with self.subTest(text=text):
                draft = parse_expense(text, "Me", "Me", "My wife", today=date(2026, 5, 23))
                self.assertIsNotNone(draft)
                self.assertEqual(draft.category, expected_category)

    def test_entry_id_is_not_parsed_as_expense(self):
        self.assertIsNone(parse_expense("1d9c9a", "My wife", "Me", "My wife", today=date(2026, 5, 23)))

    def test_unknown_category_becomes_pending_candidate(self):
        draft = parse_expense("random merchant 12", "Me", "Me", "My wife")

        self.assertIsNotNone(draft)
        self.assertEqual(draft.amount, Decimal("12"))
        self.assertIsNone(draft.category)

    def test_parse_yesterday(self):
        draft = parse_expense("food 60 yesterday", "Me", "Me", "My wife", today=date(2026, 5, 20))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.amount, Decimal("60"))
        self.assertEqual(draft.category, "Food")
        self.assertEqual(draft.description, "food")
        self.assertEqual(draft.expense_date, date(2026, 5, 19))

    def test_parse_iso_date(self):
        draft = parse_expense("groceries 45 2026-05-18", "Me", "Me", "My wife")

        self.assertIsNotNone(draft)
        self.assertEqual(draft.category, "Groceries")
        self.assertEqual(draft.description, "groceries")
        self.assertEqual(draft.expense_date, date(2026, 5, 18))

    def test_parse_day_month_date(self):
        draft = parse_expense("food 60 19th may", "Me", "Me", "My wife", today=date(2026, 5, 20))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.category, "Food")
        self.assertEqual(draft.description, "food")
        self.assertEqual(draft.expense_date, date(2026, 5, 19))

    def test_day_month_before_decimal_amount_does_not_treat_amount_as_year(self):
        draft = parse_expense("16th may 25.18 food", "Me", "Me", "My wife", today=date(2026, 5, 22))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.amount, Decimal("25.18"))
        self.assertEqual(draft.category, "Food")
        self.assertEqual(draft.expense_date, date(2026, 5, 16))

    def test_parse_month_day_date(self):
        draft = parse_expense("food 60 may 19", "Me", "Me", "My wife", today=date(2026, 5, 20))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.expense_date, date(2026, 5, 19))

    def test_parse_slash_date(self):
        draft = parse_expense("food 60 19/5", "Me", "Me", "My wife", today=date(2026, 5, 20))

        self.assertIsNotNone(draft)
        self.assertEqual(draft.expense_date, date(2026, 5, 19))

    def test_ambiguous_slash_date_needs_confirmation(self):
        draft = parse_expense("food 60 5/6", "Me", "Me", "My wife", today=date(2026, 5, 20))

        self.assertIsNotNone(draft)
        self.assertTrue(draft.needs_date_confirmation)

    def test_extract_standalone_date(self):
        parsed, ambiguous = extract_standalone_date("19th May", today=date(2026, 5, 20))

        self.assertFalse(ambiguous)
        self.assertEqual(parsed, date(2026, 5, 19))

    def test_currency_words_are_not_left_in_the_description(self):
        samples = (
            ("lunch 20 USD", "lunch", "USD", Decimal("20")),
            ("MYR 45 grab", "grab", "MYR", Decimal("45")),
            ("lunch US$20", "lunch", "USD", Decimal("20")),
            ("HK$100 taxi", "taxi", "HKD", Decimal("100")),
            ("A$30.00 coffee", "coffee", "AUD", Decimal("30.00")),
            ("NT$50 snack", "snack", "TWD", Decimal("50")),
            ("EUR 9.99 book", "book", "EUR", Decimal("9.99")),
            ("JPY 1,200 ramen", "ramen", "JPY", Decimal("1200")),
            ("1200 yen ramen", "ramen", "JPY", Decimal("1200")),
            ("50 baht lunch", "lunch", "THB", Decimal("50")),
            ("45 ringgit grab", "grab", "MYR", Decimal("45")),
            ("€9.99 book", "book", "EUR", Decimal("9.99")),
            ("£10 book", "book", "GBP", Decimal("10")),
            ("RM45 grab", "grab", "MYR", Decimal("45")),
            ("lunch $20", "lunch", "SGD", Decimal("20")),
            ("lunch S$20", "lunch", "SGD", Decimal("20")),
            ("lunch SGD 20", "lunch", "SGD", Decimal("20")),
        )
        for text, description, currency, amount in samples:
            draft = parse_expense(text, "Me", "Me", "My wife", today=date(2026, 11, 27))
            self.assertIsNotNone(draft, text)
            self.assertEqual(draft.description, description, text)
            self.assertEqual(draft.currency, currency, text)
            self.assertEqual(draft.amount, amount, text)
            self.assertEqual(draft.money_problem, "", text)

    def test_yen_sign_asks_and_zero_amounts_are_rejected(self):
        yen = parse_expense("lunch ¥1200", "Me", "Me", "My wife", today=date(2026, 11, 27))
        rejected = parse_expense("lunch USD 0", "Me", "Me", "My wife", today=date(2026, 11, 27))
        negative = parse_expense("lunch -20 USD", "Me", "Me", "My wife", today=date(2026, 11, 27))
        self.assertEqual(yen.money_problem, "yen")
        self.assertEqual(rejected.money_problem, "rejected")
        self.assertEqual(negative.money_problem, "rejected")

    def test_ordinary_three_letter_words_stay_sgd(self):
        samples = {
            "KFC 12": Decimal("12"),
            "MRT 2.50": Decimal("2.50"),
            "GST 5": Decimal("5"),
            "ATM 100": Decimal("100"),
            "pen 2": Decimal("2"),
            "coffee cup 5": Decimal("5"),
            "all 30 dinner": Decimal("30"),
            "try 10": Decimal("10"),
            "mop 15": Decimal("15"),
            "gel 8": Decimal("8"),
            "usd 12": Decimal("12"),
        }
        for text, amount in samples.items():
            draft = parse_expense(text, "Me", "Me", "My wife", today=date(2026, 11, 27))
            self.assertIsNotNone(draft, text)
            self.assertEqual(draft.money_problem, "", text)
            self.assertEqual(draft.amount, amount, text)
            if text == "usd 12":
                self.assertEqual(draft.currency, "USD", text)
                continue
            self.assertEqual(draft.currency, "SGD", text)
            for word in text.split():
                if any(character.isdigit() for character in word):
                    continue
                self.assertIn(word, draft.description, text)

    def test_plain_dollars_stay_sgd_and_a_shop_code_is_not_guessed(self):
        draft = parse_expense("grab45", "Me", "Me", "My wife", today=date(2026, 11, 27))
        self.assertEqual(draft.currency, "SGD")
        self.assertEqual(draft.amount, Decimal("45"))


if __name__ == "__main__":
    unittest.main()
