from __future__ import annotations

import shutil
import subprocess
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from getrichbot import categories
from getrichbot.cards import parse_payment_config
from getrichbot.categories import configure_category_config
from getrichbot.dashboard_view import build_dashboard_payload, limit_band
from getrichbot.models import CardUsageRecord, ExpenseRecord


def expense(
    entry_id: str,
    amount: str,
    category: str,
    *,
    logged_by: str = "Alex",
    expense_date: str = "2026-09-20",
    payment_method: str = "",
    payment_owner: str = "",
    payment_channel: str = "",
    transaction_type: str = "Expense",
    status: str = "Confirmed",
    description: str = "",
    timestamp: str = "12:00:00",
) -> ExpenseRecord:
    return ExpenseRecord(
        row_number=2,
        entry_id=entry_id,
        timestamp=timestamp,
        expense_date=expense_date,
        month=expense_date[:7],
        logged_by=logged_by,
        raw_input="sample",
        amount=Decimal(amount),
        category=category,
        description=description or category,
        input_type="fixed" if transaction_type == "Fixed" else "text",
        status=status,
        transaction_type=transaction_type,
        payment_method=payment_method,
        payment_owner=payment_owner,
        payment_channel=payment_channel,
    )


def card_usage(
    entry_id: str,
    amount: str,
    payment_method: str,
    *,
    logged_by: str = "Alex",
    usage_date: str = "2026-09-18",
    payment_owner: str = "Alex",
    description: str = "Sample clinic",
) -> CardUsageRecord:
    return CardUsageRecord(
        row_number=2,
        entry_id=entry_id,
        timestamp="09:00:00",
        usage_date=usage_date,
        month=usage_date[:7],
        logged_by=logged_by,
        raw_input="card only",
        amount=Decimal(amount),
        payment_method=payment_method,
        description=description,
        usage_type="Claimable",
        status="Confirmed",
        payment_owner=payment_owner,
        payment_channel="Online",
    )


def payment_config():
    return parse_payment_config(
        [
            ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
            ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
            ["Sample Shop Card", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
            ["Sample Travel Card", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
            ["Sample Cashback", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
            ["Sample Cash", "Alex", "Cash", "Calendar", "1", "TRUE"],
            ["Sample Mastercard", "Sam", "Credit Card", "Calendar", "1", "TRUE"],
        ],
        [
            ["Payment Method", "Owner", "Category", "Payment Channel", "Limit Amount", "Active"],
            ["Sample Visa", "Alex", "All", "All", "100", "TRUE"],
            ["Sample Shop Card", "Alex", "Food", "All", "100", "TRUE"],
            ["Sample Shop Card", "Alex", "Groceries", "PayWave", "50", "TRUE"],
            ["Sample Travel Card", "Alex", "All", "All", "100", "TRUE"],
            ["Sample Cashback", "Alex", "All", "All", "", "TRUE"],
            ["Sample Mastercard", "Sam", "All", "All", "200", "TRUE"],
        ],
    )


class DashboardViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original_config = {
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
        configure_category_config(
            {
                "variable_categories": ["Food", "Groceries", "Transport", "Income - Sample Pay"],
                "fixed_categories": ["Sample Bills"],
                "category_keywords": {},
                "priority_keywords": [],
                "shopping_keywords": [],
                "shopping_categories": {},
                "category_aliases": {},
                "source": "test",
            }
        )

    @classmethod
    def tearDownClass(cls):
        configure_category_config(cls.original_config)

    def test_color_bands_match_the_bot(self):
        self.assertEqual(limit_band(Decimal("59.99")), "green")
        self.assertEqual(limit_band(Decimal("60")), "yellow")
        self.assertEqual(limit_band(Decimal("79.99")), "yellow")
        self.assertEqual(limit_band(Decimal("80")), "orange")
        self.assertEqual(limit_band(Decimal("94.99")), "orange")
        self.assertEqual(limit_band(Decimal("95")), "red")

    def test_dashboard_shapes_sheet_rows_without_a_second_copy(self):
        records = [
            expense("aa1001", "60.00", "Food", payment_method="Sample Visa", payment_owner="", description="Sample cafe"),
            expense("aa1002", "80.00", "Food", payment_method="Sample Shop Card", payment_owner="Alex", description="Sample dinner"),
            expense("aa1003", "40.00", "Groceries", payment_method="Sample Shop Card", payment_owner="Alex", payment_channel="PayWave"),
            expense("aa1004", "95.00", "Transport", payment_method="Sample Travel Card", payment_owner="Alex"),
            expense("aa1005", "100.00", "Income - Sample Pay", logged_by="Alex", transaction_type="Income", description="Sample pay"),
            expense("aa1006", "40.00", "Income - Sample Pay", logged_by="Sam", transaction_type="Income", description="Sample other pay"),
            expense("aa1007", "7.00", "Food", logged_by="Alex", payment_method="Sample Mastercard", payment_owner="Sam", description="Sample market"),
            expense("aa1008", "5.00", "Transport", logged_by="Sam", payment_method="Sample Mastercard", payment_owner="Sam"),
            expense("aa1009", "20.00", "Sample Bills", transaction_type="Fixed", description="Sample rent"),
            expense("aa1010", "999.00", "Not A Real Category", description="Should stay out of the month"),
            expense("aa1011", "3.00", "Food", expense_date="2026-08-11", description="Sample august"),
            expense("aa1012", "500.00", "Food", status="Pending", description="Not confirmed"),
        ]
        usage = [
            card_usage("cc1001", "12.00", "Sample Cashback"),
            card_usage("cc1002", "999.00", "Sample Visa", description="Card only sample"),
        ]

        mine = build_dashboard_payload(
            viewer_label="Alex",
            scope="Alex",
            records=records,
            card_usage=usage,
            payment_config=payment_config(),
            today=date(2026, 9, 26),
            household_labels=("Alex", "Sam"),
        )
        both = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=records,
            card_usage=usage,
            payment_config=payment_config(),
            today=date(2026, 9, 26),
        )

        self.assertEqual(
            [item["id"] for item in mine["recent"]],
            ["aa1010", "aa1009", "aa1007", "aa1005", "aa1004", "aa1003", "aa1002", "aa1001", "cc1002", "cc1001", "aa1011"],
        )
        self.assertIn("aa1008", [item["id"] for item in both["recent"]])
        self.assertNotIn("aa1008", [item["id"] for item in mine["recent"]])
        self.assertNotIn("aa1012", [item["id"] for item in both["recent"]])
        partner_card = next(item for item in mine["recent"] if item["id"] == "aa1007")
        self.assertEqual(partner_card["logged_by"], "Alex")
        self.assertEqual(partner_card["payment_owner"], "Sam")
        blank_owner = next(item for item in mine["recent"] if item["id"] == "aa1001")
        self.assertEqual(blank_owner["payment_owner"], "Alex")
        income = next(item for item in mine["recent"] if item["id"] == "aa1005")
        self.assertEqual(income["kind"], "income")
        self.assertEqual(income["payment_method"], "")

        september = mine["months"][1]
        self.assertEqual(september["label"], "September 2026")
        self.assertEqual(september["total_income"], "140.00")
        self.assertEqual(
            september["income"],
            [
                {
                    "category": "Income - Sample Pay",
                    "amount": "140.00",
                    "transactions": [
                        {"id": "aa1006", "shop": "Sample other pay", "date": "2026-09-20", "amount": "40.00", "payment_method": ""},
                        {"id": "aa1005", "shop": "Sample pay", "date": "2026-09-20", "amount": "100.00", "payment_method": ""},
                    ],
                }
            ],
        )
        self.assertNotIn("logged_by", september["income"][0])
        self.assertEqual(september["total_expenses"], "307.00")
        self.assertEqual(september["net"], "-167.00")
        self.assertNotIn("Not A Real Category", [item["category"] for item in september["expenses"]])
        self.assertEqual(mine["months"][0]["total_expenses"], "3.00")
        self.assertFalse(mine["agent_eval"]["scoring"])

        capped = {card["name"]: card for card in mine["cards"]["capped"]}
        uncapped = {card["name"]: card for card in mine["cards"]["uncapped"]}
        self.assertEqual(capped["Sample Visa"]["limits"][0]["band"], "red")
        self.assertEqual(capped["Sample Visa"]["limits"][0]["spent"], "1059.00")
        shop_limits = {item["label"]: item for item in capped["Sample Shop Card"]["limits"]}
        self.assertEqual(shop_limits["Food"]["band"], "orange")
        self.assertEqual(shop_limits["Groceries / PayWave"]["band"], "orange")
        self.assertEqual(capped["Sample Travel Card"]["limits"][0]["band"], "red")
        self.assertEqual(uncapped["Sample Cashback"]["spent"], "12.00")
        self.assertEqual(uncapped["Sample Cashback"]["limits"], [])
        self.assertNotIn("Sample Mastercard", capped)
        self.assertNotIn("Sample Cash", {**capped, **uncapped})
        self.assertNotIn("aa1012", [item["id"] for item in mine["recent"]])

    def test_paynow_recent_row_keeps_a_blank_payment_owner(self):
        records = [
            expense(
                "pay001",
                "2301.30",
                "",
                logged_by="Alex",
                expense_date="2026-10-10",
                payment_method="PayNow",
                payment_owner="",
                description="SAMPLE HELPER",
            )
        ]
        payload = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=records,
            card_usage=[],
            payment_config=payment_config(),
            today=date(2026, 10, 10),
        )
        shown = payload["recent"][0]
        self.assertEqual(shown["payment_method"], "PayNow")
        self.assertEqual(shown["payment_owner"], "")
        self.assertEqual(shown["payment_channel"], "")

    def test_transactions_include_every_month_that_has_a_row(self):
        records = [
            expense(f"aa{index:04d}", "1.00", "Food", timestamp=f"{index % 24:02d}:00:00", expense_date="2026-09-01")
            for index in range(41)
        ]
        records.extend(
            [
                expense("aug001", "2.00", "Food", expense_date="2026-08-31", description="Sample august"),
                expense("jul001", "3.00", "Food", expense_date="2026-07-31", description="Sample july"),
                expense("old001", "8.00", "Food", expense_date="2024-03-02", description="Sample archive"),
                expense("late001", "4.00", "Food", expense_date="2026-09-30", description="Sample later"),
                expense("blank001", "6.00", "Food", expense_date="", description="Sample undated"),
                expense("pending001", "9.00", "Food", expense_date="2024-03-03", status="Pending", description="Sample pending"),
            ]
        )
        usage = [card_usage("oldcard", "5.00", "Sample Visa", usage_date="2026-08-02", description="Sample old card")]

        payload = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=records,
            card_usage=usage,
            payment_config=payment_config(),
            today=date(2026, 9, 26),
        )

        ids = [item["id"] for item in payload["recent"]]
        self.assertEqual(len([item for item in ids if item.startswith("aa")]), 41)
        self.assertIn("aug001", ids)
        self.assertIn("jul001", ids)
        self.assertIn("old001", ids)
        self.assertIn("late001", ids)
        self.assertIn("oldcard", ids)
        self.assertNotIn("blank001", ids)
        self.assertNotIn("pending001", ids)
        self.assertEqual(payload["transaction_current"], "2026-09")
        self.assertEqual(
            [item["id"] for item in payload["transaction_months"]],
            ["2024-03", "2026-07", "2026-08", "2026-09"],
        )
        march = next(item for item in payload["transaction_months"] if item["id"] == "2024-03")
        self.assertEqual(march["label"], "March")
        self.assertEqual(march["year"], "2024")
        self.assertEqual(march["month"], "03")

    def test_transaction_catalog_keeps_the_open_month_when_it_has_no_rows(self):
        payload = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=[expense("dec001", "2.00", "Food", expense_date="2025-12-31")],
            card_usage=[],
            payment_config=payment_config(),
            today=date(2026, 1, 1),
        )

        self.assertEqual([item["id"] for item in payload["recent"]], ["dec001"])
        self.assertEqual(payload["transaction_current"], "2026-01")
        self.assertEqual([item["id"] for item in payload["transaction_months"]], ["2025-12", "2026-01"])

    def test_card_transactions_match_owner_method_and_current_period(self):
        records = [
            expense(
                "cafe",
                "18.50",
                "Food",
                payment_method="Sample Visa",
                payment_owner="Alex",
                description="Sample cafe",
                expense_date="2026-09-20",
                timestamp="15:00:00",
            ),
            expense(
                "blank",
                "3.00",
                "Food",
                payment_method="Sample Visa",
                payment_owner="",
                description="Sample blank owner",
                expense_date="2026-09-20",
                timestamp="12:00:00",
            ),
            expense(
                "casefold",
                "1.00",
                "Food",
                payment_method="sample visa",
                payment_owner="Alex",
                description="Sample case",
                expense_date="2026-09-01",
                timestamp="08:00:00",
            ),
            expense(
                "older",
                "9.00",
                "Food",
                payment_method="Sample Visa",
                payment_owner="Alex",
                description="Sample old",
                expense_date="2026-08-02",
            ),
            expense(
                "partner",
                "7.00",
                "Food",
                logged_by="Alex",
                payment_method="Sample Mastercard",
                payment_owner="Sam",
                description="Sample partner shop",
            ),
            expense(
                "income",
                "100.00",
                "Income - Sample Pay",
                transaction_type="Income",
                payment_method="Sample Visa",
                payment_owner="Alex",
                description="Sample pay",
            ),
            expense(
                "fixed",
                "20.00",
                "Sample Bills",
                transaction_type="Fixed",
                payment_method="Sample Visa",
                payment_owner="Alex",
                description="Sample rent",
            ),
            expense(
                "pending",
                "8.00",
                "Food",
                status="Pending",
                payment_method="Sample Visa",
                payment_owner="Alex",
                description="Sample pending",
            ),
            expense(
                "cash",
                "2.00",
                "Food",
                payment_method="Sample Cash",
                payment_owner="Alex",
                description="Sample cash",
            ),
            expense(
                "sam-blank",
                "11.00",
                "Food",
                logged_by="Sam",
                payment_method="Sample Visa",
                payment_owner="",
                description="Sample sam blank",
            ),
        ]
        usage = [
            card_usage("clinic", "12.00", "Sample Cashback", description="Sample clinic"),
            card_usage(
                "claim",
                "1.25",
                "Sample Visa",
                description="Sample claim",
                usage_date="2026-09-21",
                payment_owner="Alex",
            ),
        ]

        mine = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=records,
            card_usage=usage,
            payment_config=payment_config(),
            today=date(2026, 9, 26),
            cards_scope="mine",
            household_labels=("Alex", "Sam"),
        )
        other = build_dashboard_payload(
            viewer_label="Alex",
            scope="Alex",
            records=records,
            card_usage=usage,
            payment_config=payment_config(),
            today=date(2026, 9, 26),
            cards_scope="other",
            household_labels=("Alex", "Sam"),
        )

        self.assertNotIn("transactions", mine["cards"])
        visa = next(card for card in mine["cards"]["capped"] if card["name"] == "Sample Visa")
        cashback = next(card for card in mine["cards"]["uncapped"] if card["name"] == "Sample Cashback")
        self.assertEqual(
            visa["transactions"],
            [
                {"shop": "Sample claim", "date": "2026-09-21", "amount": "1.25"},
                {"shop": "Sample cafe", "date": "2026-09-20", "amount": "18.50"},
                {"shop": "Sample blank owner", "date": "2026-09-20", "amount": "3.00"},
                {"shop": "Sample case", "date": "2026-09-01", "amount": "1.00"},
            ],
        )
        self.assertEqual(set(visa["transactions"][0]), {"shop", "date", "amount"})
        self.assertEqual(visa["spent"], "23.75")
        self.assertEqual(cashback["transactions"], [{"shop": "Sample clinic", "date": "2026-09-18", "amount": "12.00"}])
        alex_shops = [row["shop"] for card in mine["cards"]["capped"] + mine["cards"]["uncapped"] for row in card["transactions"]]
        self.assertNotIn("Sample partner shop", alex_shops)
        self.assertNotIn("Sample old", alex_shops)
        self.assertNotIn("Sample pay", alex_shops)
        self.assertNotIn("Sample rent", alex_shops)
        self.assertNotIn("Sample pending", alex_shops)
        self.assertNotIn("Sample cash", alex_shops)
        self.assertNotIn("Sample sam blank", alex_shops)

        mastercard = next(card for card in other["cards"]["capped"] if card["name"] == "Sample Mastercard")
        self.assertEqual(mastercard["transactions"], [{"shop": "Sample partner shop", "date": "2026-09-20", "amount": "7.00"}])
        self.assertNotIn("Sample cafe", [row["shop"] for row in mastercard["transactions"]])

    def test_cards_toggle_shows_the_other_persons_cards(self):
        records = [
            expense("aa1001", "60.00", "Food", payment_method="Sample Visa", payment_owner="Alex"),
            expense("aa1002", "190.00", "Transport", logged_by="Sam", payment_method="Sample Mastercard", payment_owner="Sam"),
            expense("aa1003", "12.00", "Food", logged_by="Sam", payment_method="Sample Spare", payment_owner="Sam"),
        ]
        config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
                ["Sample Mastercard", "Sam", "Credit Card", "Calendar", "1", "TRUE"],
                ["Sample Spare", "Sam", "Credit Card", "Calendar", "1", "TRUE"],
            ],
            [
                ["Payment Method", "Owner", "Category", "Limit Amount", "Active"],
                ["Sample Visa", "Alex", "All", "100", "TRUE"],
                ["Sample Mastercard", "Sam", "All", "200", "TRUE"],
                ["Sample Spare", "Sam", "All", "", "TRUE"],
            ],
        )

        mine = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=records,
            card_usage=[],
            payment_config=config,
            today=date(2026, 9, 26),
            cards_scope="mine",
            household_labels=("Alex", "Sam"),
        )
        other = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=records,
            card_usage=[],
            payment_config=config,
            today=date(2026, 9, 26),
            cards_scope="other",
            household_labels=("Alex", "Sam"),
        )

        self.assertEqual(mine["cards"]["owner"], "Alex")
        self.assertEqual(mine["cards"]["other_label"], "Sam")
        self.assertIn("Sample Visa", {card["name"] for card in mine["cards"]["capped"]})
        self.assertNotIn("Sample Mastercard", {card["name"] for card in mine["cards"]["capped"]})

        self.assertEqual(other["cards"]["owner"], "Sam")
        self.assertEqual(other["cards"]["showing"], "other")
        capped = {card["name"]: card for card in other["cards"]["capped"]}
        uncapped = {card["name"]: card for card in other["cards"]["uncapped"]}
        self.assertEqual(capped["Sample Mastercard"]["limits"][0]["band"], "red")
        self.assertEqual(capped["Sample Mastercard"]["limits"][0]["spent"], "190.00")
        self.assertEqual(uncapped["Sample Spare"]["spent"], "12.00")
        self.assertEqual(uncapped["Sample Spare"]["limits"], [])
        self.assertNotIn("Sample Visa", {**capped, **uncapped})
        self.assertEqual(other["months"][1]["total_expenses"], mine["months"][1]["total_expenses"])
        self.assertIn("Food", other["edit_choices"]["expense_categories"])
        self.assertTrue(any(card["name"] == "Sample Mastercard" and card["owner"] == "Sam" for card in other["edit_choices"]["cards"]))

    def test_blank_category_filter_reads_the_blank_cell(self):
        records = [
            expense("aa1001", "18.50", "Food", description="Sample cafe"),
            expense("aa1002", "9.99", "", description="Sample stall", payment_method="Sample Visa", payment_owner="Alex"),
            expense("aa1003", "4.00", "", description="Sample draft", status="Pending"),
            expense("aa1004", "20.00", "Income - Sample Pay", transaction_type="Income", description="Sample pay"),
            expense("aa1005", "3.00", "", transaction_type="Income", description="Sample blank income"),
        ]
        usage = [card_usage("cc1001", "12.00", "Sample Cashback")]

        full = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=records,
            card_usage=usage,
            payment_config=payment_config(),
            today=date(2026, 9, 26),
        )
        filtered = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=records,
            card_usage=usage,
            payment_config=payment_config(),
            today=date(2026, 9, 26),
            missing_category=True,
        )

        self.assertEqual(
            [item["id"] for item in full["recent"]],
            ["aa1005", "aa1004", "aa1002", "aa1001", "cc1001"],
        )
        self.assertEqual([item["id"] for item in filtered["recent"]], ["aa1002"])
        self.assertEqual(filtered["recent"][0]["category"], "")
        self.assertNotIn("pending", filtered["recent"][0])
        self.assertIn("aa1001", [item["id"] for item in full["recent"]])
        self.assertIn("cc1001", [item["id"] for item in full["recent"]])

    def test_recent_person_filter_follows_logged_by_and_keeps_label_order(self):
        records = [
            expense(
                "aa1001",
                "18.50",
                "Food",
                logged_by="Alex",
                payment_method="Sample Mastercard",
                payment_owner="Sam",
                description="Sample cafe",
                timestamp="15:00:00",
            ),
            expense(
                "bb2002",
                "12.40",
                "Groceries",
                logged_by="Sam",
                payment_method="Sample Mastercard",
                payment_owner="Sam",
                description="Sample market",
                timestamp="14:00:00",
            ),
            expense(
                "cc3003",
                "4.00",
                "",
                logged_by="Sam",
                payment_method="Sample Visa",
                payment_owner="Alex",
                description="Sample stall",
                timestamp="13:00:00",
            ),
            expense(
                "dd4004",
                "9.00",
                "Food",
                logged_by="Alex",
                status="Pending",
                description="Not confirmed",
                timestamp="16:00:00",
            ),
        ]
        usage = [card_usage("ee5005", "6.00", "Sample Cashback", logged_by="Alex", payment_owner="Sam")]
        labels = ("Sam", "Alex")
        shared = {
            "records": records,
            "card_usage": usage,
            "payment_config": payment_config(),
            "today": date(2026, 9, 26),
            "household_labels": labels,
        }

        opened_by_alex = build_dashboard_payload(viewer_label="Alex", scope="both", **shared)
        opened_by_sam = build_dashboard_payload(viewer_label="Sam", scope="both", **shared)

        self.assertEqual(opened_by_alex["household_labels"], ["Sam", "Alex"])
        self.assertEqual(opened_by_sam["household_labels"], ["Sam", "Alex"])
        self.assertEqual(opened_by_alex["scope"], "both")
        self.assertEqual(
            [item["id"] for item in opened_by_alex["recent"]],
            ["aa1001", "bb2002", "cc3003", "ee5005"],
        )
        self.assertEqual(
            [item["id"] for item in opened_by_sam["recent"]],
            [item["id"] for item in opened_by_alex["recent"]],
        )

        alex_rows = build_dashboard_payload(viewer_label="Sam", scope="Alex", **shared)
        sam_rows = build_dashboard_payload(viewer_label="Alex", scope="Sam", missing_category=True, **shared)
        sam_full = build_dashboard_payload(viewer_label="Alex", scope="Sam", **shared)

        self.assertEqual([item["id"] for item in alex_rows["recent"]], ["aa1001", "ee5005"])
        self.assertEqual(alex_rows["recent"][0]["payment_owner"], "Sam")
        self.assertEqual(alex_rows["recent"][0]["logged_by"], "Alex")
        self.assertEqual([item["id"] for item in sam_full["recent"]], ["bb2002", "cc3003"])
        self.assertEqual(sam_full["recent"][1]["payment_owner"], "Alex")
        self.assertEqual([item["id"] for item in sam_rows["recent"]], ["cc3003"])
        self.assertEqual(alex_rows["cards"]["owner"], "Sam")
        self.assertEqual(sam_full["cards"]["owner"], "Alex")
        self.assertEqual(alex_rows["cards_scope"], "mine")

        with self.assertRaises(ValueError):
            build_dashboard_payload(viewer_label="Alex", scope="mine", **shared)

    def test_previous_cycle_and_person_totals_follow_each_cards_spend(self):
        today = date(2026, 9, 20)
        config = parse_payment_config(
            [
                ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
                ["Sample Billing", "Alex", "Credit Card", "Billing", "17", "TRUE"],
                ["Sample Cash", "Alex", "Cash", "Calendar", "1", "TRUE"],
                ["Sample PayNow", "Alex", "PayNow", "Calendar", "1", "TRUE"],
                ["Sample Bank", "Alex", "Bank", "Calendar", "1", "TRUE"],
                ["Sample Mastercard", "Sam", "Credit Card", "Calendar", "1", "TRUE"],
                ["Sample Spare", "Sam", "Credit Card", "Calendar", "1", "TRUE"],
            ],
            [
                ["Payment Method", "Owner", "Category", "Limit Amount", "Active"],
                ["Sample Visa", "Alex", "All", "100", "TRUE"],
                ["Sample Billing", "Alex", "All", "200", "TRUE"],
                ["Sample Mastercard", "Sam", "All", "200", "TRUE"],
            ],
        )
        records = [
            expense("calnow", "10.00", "Food", expense_date="2026-09-05", payment_method="Sample Visa", payment_owner="Alex"),
            expense("calold", "30.00", "Food", expense_date="2026-08-10", payment_method="Sample Visa", payment_owner="Alex"),
            expense("billnow", "7.25", "Food", expense_date="2026-09-18", payment_method="Sample Billing", payment_owner="Alex"),
            expense("billold", "4.50", "Food", expense_date="2026-08-20", payment_method="Sample Billing", payment_owner="Alex"),
            expense("billmid", "2.00", "Food", expense_date="2026-09-10", payment_method="Sample Billing", payment_owner="Alex"),
            expense("cashnow", "50.00", "Food", expense_date="2026-09-05", payment_method="Sample Cash", payment_owner="Alex"),
            expense("paynow", "9.00", "Food", expense_date="2026-09-05", payment_method="Sample PayNow", payment_owner="Alex"),
            expense("bankold", "80.00", "Food", expense_date="2026-08-10", payment_method="Sample Bank", payment_owner="Alex"),
            expense("blank", "1.00", "Food", expense_date="2026-09-05", logged_by="Alex", payment_method="Sample Visa", payment_owner=""),
            expense("partner", "3.00", "Food", expense_date="2026-09-06", logged_by="Alex", payment_method="Sample Mastercard", payment_owner="Sam"),
            expense("samnow", "5.00", "Food", expense_date="2026-09-06", logged_by="Sam", payment_method="Sample Mastercard", payment_owner="Sam"),
            expense("samold", "8.00", "Food", expense_date="2026-08-12", logged_by="Sam", payment_method="Sample Mastercard", payment_owner="Sam"),
            expense("sparenow", "1.50", "Food", expense_date="2026-09-08", logged_by="Sam", payment_method="Sample Spare", payment_owner="Sam"),
            expense("spareold", "2.25", "Food", expense_date="2026-08-15", logged_by="Sam", payment_method="Sample Spare", payment_owner="Sam"),
        ]
        usage = [
            card_usage("use-now", "6.00", "Sample Visa", usage_date="2026-09-04", payment_owner="Alex", description="Claimable cafe"),
            card_usage("use-old", "1.75", "Sample Visa", usage_date="2026-08-11", payment_owner="Alex", description="Claimable shop"),
        ]
        shared = {
            "records": records,
            "card_usage": usage,
            "payment_config": config,
            "today": today,
            "household_labels": ("Alex", "Sam"),
        }

        def shown(payload):
            cards = payload["cards"]
            return cards["capped"] + cards["uncapped"]

        with patch("getrichbot.cards.card_use_warning", side_effect=AssertionError("reminder")):
            current = build_dashboard_payload(viewer_label="Alex", scope="both", cards_scope="Alex", **shared)
            previous = build_dashboard_payload(
                viewer_label="Alex",
                scope="both",
                cards_scope="Alex",
                cycle_offset=-1,
                **shared,
            )
            bad = build_dashboard_payload(
                viewer_label="Sam",
                scope="Alex",
                cards_scope="Sam",
                cycle_offset=4,
                **shared,
            )
            alone = build_dashboard_payload(
                viewer_label="Alex",
                scope="Alex",
                records=records,
                card_usage=usage,
                payment_config=config,
                today=today,
                household_labels=("Alex",),
                cycle_offset=-1,
            )
            no_cards = build_dashboard_payload(
                viewer_label="Alex",
                scope="both",
                records=[],
                card_usage=[],
                payment_config=parse_payment_config(
                    [
                        ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                        ["Sample Cash", "Sam", "Cash", "Calendar", "1", "TRUE"],
                        ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
                    ],
                    [["Payment Method", "Owner", "Category", "Limit Amount", "Active"]],
                ),
                today=today,
                household_labels=("Alex", "Sam"),
            )

        visa = next(card for card in shown(current) if card["name"] == "Sample Visa")
        billing = next(card for card in shown(current) if card["name"] == "Sample Billing")
        self.assertEqual(visa["period_start"], "2026-09-01")
        self.assertEqual(visa["period_end"], "2026-09-30")
        self.assertEqual(billing["period_start"], "2026-09-17")
        self.assertEqual(billing["period_end"], "2026-10-16")
        self.assertEqual(current["cards"]["title"], "Card summary")
        self.assertEqual(current["cards"]["cycle"], 0)

        previous_cards = shown(previous)
        previous_visa = next(card for card in previous_cards if card["name"] == "Sample Visa")
        previous_billing = next(card for card in previous_cards if card["name"] == "Sample Billing")
        self.assertEqual(previous_visa["period_start"], "2026-08-01")
        self.assertEqual(previous_visa["period_end"], "2026-08-31")
        self.assertEqual(previous_billing["period_start"], "2026-08-17")
        self.assertEqual(previous_billing["period_end"], "2026-09-16")
        self.assertEqual(previous["cards"]["title"], "Card summary - Last cycle")
        self.assertEqual(previous["cards"]["cycle"], -1)
        self.assertNotIn("warning", previous["cards"])

        def total_for(payload, label):
            return next(item["spent"] for item in payload["person_totals"] if item["label"] == label)

        def card_sum(payload):
            return sum((Decimal(card["spent"]) for card in shown(payload)), Decimal("0"))

        self.assertEqual(Decimal(total_for(current, "Andy")), card_sum(current))
        self.assertEqual(Decimal(total_for(previous, "Andy")), card_sum(previous))
        sam_current = build_dashboard_payload(viewer_label="Alex", scope="both", cards_scope="Sam", **shared)
        sam_previous = build_dashboard_payload(
            viewer_label="Alex",
            scope="Sam",
            cards_scope="Sam",
            cycle_offset=-1,
            **shared,
        )
        self.assertEqual(Decimal(total_for(sam_current, "FX")), card_sum(sam_current))
        self.assertEqual(Decimal(total_for(sam_previous, "FX")), card_sum(sam_previous))
        self.assertEqual(total_for(current, "Andy"), total_for(sam_current, "Andy"))
        self.assertEqual(total_for(previous, "FX"), total_for(sam_previous, "FX"))
        self.assertEqual(total_for(current, "Andy"), "24.25")
        self.assertEqual(total_for(previous, "Andy"), "38.25")
        self.assertEqual(total_for(sam_current, "FX"), "9.50")
        self.assertEqual(total_for(sam_previous, "FX"), "10.25")
        self.assertNotIn("Sample Cash", {card["name"] for card in shown(current)})
        self.assertEqual(bad["cards"]["cycle"], 0)
        self.assertEqual(bad["cards"]["title"], "Card summary")
        self.assertEqual(total_for(bad, "FX"), total_for(sam_current, "FX"))
        self.assertEqual([item["label"] for item in alone["person_totals"]], ["Andy"])
        self.assertEqual(total_for(no_cards, "FX"), "0.00")
        self.assertEqual(len(no_cards["person_totals"]), 2)

    def test_missing_card_setup_hides_totals_and_a_person_with_no_cards_shows_zero(self):
        hidden = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=[],
            card_usage=[],
            payment_config=None,
            today=date(2026, 9, 26),
            household_labels=("Alex", "Sam"),
            cards_error="Card setup could not be read. Nothing was changed.",
        )
        no_cards = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=[],
            card_usage=[],
            payment_config=parse_payment_config(
                [
                    ["Payment Method", "Owner", "Type", "Cycle Type", "Cycle Start Day", "Active"],
                    ["Sample Visa", "Alex", "Credit Card", "Calendar", "1", "TRUE"],
                ],
                [["Payment Method", "Owner", "Category", "Limit Amount", "Active"]],
            ),
            today=date(2026, 9, 26),
            household_labels=("Alex", "Sam"),
        )

        self.assertEqual(hidden["person_totals"], [])
        fx = next(item for item in no_cards["person_totals"] if item["label"] == "FX")
        self.assertEqual(fx["spent"], "0.00")

    def test_month_category_rows_add_up_to_the_cell(self):
        configure_category_config(
            {
                "variable_categories": ["Food", "Groceries", "Transport", "Shopping - Me", "Income - Sample Pay"],
                "fixed_categories": ["Sample Bills"],
                "category_keywords": {},
                "priority_keywords": [],
                "shopping_keywords": [],
                "shopping_categories": {},
                "category_aliases": {},
                "source": "test",
            }
        )
        try:
            today = date(2026, 9, 15)
            records = [
                expense("shop01", "10.00", "Shopping - Me", expense_date="2026-08-02", description="Old stall", timestamp="09:00:00"),
                expense("shop02", "3.50", "Shopping - Me", expense_date="2026-08-20", description="New stall", timestamp="18:00:00"),
                expense("shop03", "1.25", "Shopping - Me", expense_date="2026-08-20", description="Later stall", timestamp="19:00:00"),
                expense("shopnow", "6.00", "Shopping - Me", expense_date="2026-09-10", description="Mid stall", timestamp="11:00:00"),
                expense("shoptoday", "2.00", "Shopping - Me", expense_date="2026-09-15", description="Today stall", timestamp="12:00:00"),
                expense("shoptomorrow", "99.00", "Shopping - Me", expense_date="2026-09-16", description="Tomorrow stall"),
                expense("pending", "40.00", "Shopping - Me", expense_date="2026-08-20", status="Pending", description="Not confirmed"),
                expense("foodold", "7.00", "Food", expense_date="2026-08-20", description="August food"),
            ]
            usage = [
                card_usage("cardold", "50.00", "Sample Visa", usage_date="2026-08-20", description="Card only shop"),
            ]
            shared = {
                "records": records,
                "card_usage": usage,
                "payment_config": payment_config(),
                "today": today,
                "household_labels": ("Alex", "Sam"),
            }
            both = build_dashboard_payload(viewer_label="Alex", scope="both", **shared)
            alex = build_dashboard_payload(viewer_label="Sam", scope="Alex", **shared)
            sam = build_dashboard_payload(viewer_label="Alex", scope="Sam", missing_category=True, **shared)

            def shopping(payload, index):
                month = payload["months"][index]
                return next(item for item in month["expenses"] if item["category"] == "Shopping - Me")

            previous = shopping(both, 0)
            current = shopping(both, 1)
            self.assertEqual([row["shop"] for row in previous["transactions"]], ["Later stall", "New stall", "Old stall"])
            self.assertEqual(sum(Decimal(row["amount"]) for row in previous["transactions"]), Decimal(previous["amount"]))
            self.assertEqual(previous["amount"], "14.75")
            self.assertEqual([row["shop"] for row in current["transactions"]], ["Today stall", "Mid stall"])
            self.assertNotIn("Tomorrow stall", [row["shop"] for row in current["transactions"]])
            self.assertEqual(current["amount"], "8.00")
            self.assertEqual(sum(Decimal(row["amount"]) for row in current["transactions"]), Decimal(current["amount"]))
            self.assertNotIn("Card only shop", [row["shop"] for row in previous["transactions"] + current["transactions"]])
            self.assertEqual(shopping(alex, 0)["transactions"], previous["transactions"])
            self.assertEqual(shopping(sam, 0)["transactions"], previous["transactions"])
            self.assertEqual(shopping(alex, 1)["transactions"], current["transactions"])
            self.assertEqual(shopping(sam, 1)["transactions"], current["transactions"])
            self.assertEqual(both["months"][1]["end"], "2026-09-15")
            self.assertEqual(both["months"][0]["end"], "2026-08-31")
        finally:
            configure_category_config(
                {
                    "variable_categories": ["Food", "Groceries", "Transport", "Income - Sample Pay"],
                    "fixed_categories": ["Sample Bills"],
                    "category_keywords": {},
                    "priority_keywords": [],
                    "shopping_keywords": [],
                    "shopping_categories": {},
                    "category_aliases": {},
                    "source": "test",
                }
            )

    def test_month_row_shows_the_stored_card_on_the_date_line(self):
        today = date(2026, 12, 4)
        records = [
            expense(
                "food1",
                "42.50",
                "Food",
                expense_date="2026-12-02",
                description="Sample Cafe",
                payment_method="Sample Visa",
                timestamp="12:00:00",
            ),
            expense(
                "food2",
                "24.00",
                "Food",
                expense_date="2026-12-03",
                description="Sample Noodles",
                payment_method="  Sample Plus  ",
                timestamp="13:00:00",
            ),
            expense(
                "food3",
                "20.20",
                "Food",
                expense_date="2026-12-01",
                description="Sample Bakery",
                payment_method="   ",
                timestamp="11:00:00",
            ),
            expense(
                "pay1",
                "100.00",
                "Income - Sample Pay",
                expense_date="2026-12-02",
                description="Sample Pay",
                payment_method="Sample Visa",
                transaction_type="Income",
            ),
            expense(
                "old",
                "9.00",
                "Food",
                expense_date="2026-11-02",
                description="Old food",
                payment_method="Sample Gold",
            ),
        ]
        usage = [
            card_usage("card1", "50.00", "Sample Visa", usage_date="2026-12-02", description="Card only shop"),
        ]
        payload = build_dashboard_payload(
            viewer_label="Alex",
            scope="both",
            records=records,
            card_usage=usage,
            payment_config=payment_config(),
            today=today,
            household_labels=("Alex", "Sam"),
        )
        december = next(month for month in payload["months"] if month["label"] == "December 2026")
        food = next(item for item in december["expenses"] if item["category"] == "Food")
        self.assertEqual(
            [(row["id"], row["shop"], row["date"], row["payment_method"], row["amount"]) for row in food["transactions"]],
            [
                ("food2", "Sample Noodles", "2026-12-03", "Sample Plus", "24.00"),
                ("food1", "Sample Cafe", "2026-12-02", "Sample Visa", "42.50"),
                ("food3", "Sample Bakery", "2026-12-01", "", "20.20"),
            ],
        )
        self.assertEqual(set(food["transactions"][0]), {"id", "shop", "date", "amount", "payment_method"})
        self.assertEqual(sum(Decimal(row["amount"]) for row in food["transactions"]), Decimal(food["amount"]))
        self.assertEqual(food["amount"], "86.70")
        self.assertNotIn("Card only shop", [row["shop"] for row in food["transactions"]])
        self.assertNotIn("Old food", [row["shop"] for row in food["transactions"]])
        income = next(item for item in december["income"] if item["category"] == "Income - Sample Pay")
        self.assertEqual(income["transactions"][0]["shop"], "Sample Pay")
        self.assertEqual(income["transactions"][0]["id"], "pay1")
        self.assertEqual(income["transactions"][0]["payment_method"], "")
        self.assertEqual(sum(Decimal(row["amount"]) for row in income["transactions"]), Decimal(income["amount"]))
        visa = next(card for card in payload["cards"]["capped"] if card["name"] == "Sample Visa")
        self.assertTrue(visa["transactions"])
        self.assertTrue(all(set(row) == {"shop", "date", "amount"} for row in visa["transactions"]))

        script = Path(__file__).resolve().parents[1].joinpath("getrichbot", "dashboard.js").read_text(encoding="utf-8")
        self.assertIn('shop.append(el("div", "tx-date", monthDateLine(entry)));', script)
        start = script.index("function monthDateLine")
        fn = script[start:script.index("\nfunction ", start)].rstrip()
        self.assertEqual(
            fn,
            "\n".join(
                [
                    "function monthDateLine(entry) {",
                    "  const when = prettyDate(entry.date);",
                    "  const card = String((entry && entry.payment_method) || \"\").trim();",
                    "  if (!card) return when;",
                    '  return when + " · " + card;',
                    "}",
                ]
            ),
        )
        cards = script.split("function renderCardTransactions", 1)[1].split("function renderMonth", 1)[0]
        self.assertNotIn("monthDateLine", cards)
        self.assertNotIn("payment_method", cards)
        opened = script.split("function renderMonthTransactions", 1)[1].split("function monthDateLine", 1)[0]
        self.assertNotIn("fetch(", opened)
        self.assertNotIn("loadDashboard", opened)
        self.assertIn("month-tx", opened)
        self.assertIn("openMonthTransaction", opened)


def test_month_tap_keeps_a_claim_and_stays_when_the_row_is_gone():
    usage = [
        card_usage(
            "food1",
            "42.50",
            "Sample Visa",
            usage_date="2026-12-02",
            description="Sample Cafe",
        )
    ]
    payload = build_dashboard_payload(
        viewer_label="Alex",
        scope="both",
        records=[],
        card_usage=usage,
        payment_config=payment_config(),
        today=date(2026, 12, 4),
        household_labels=("Alex", "Sam"),
    )
    claimed = next(item for item in payload["recent"] if item["id"] == "food1")
    listed = [
        row["id"]
        for month in payload["months"]
        for group in ("expenses", "income")
        for item in month[group]
        for row in item["transactions"]
    ]
    assert claimed["kind"] == "card_only"
    assert claimed["source"] == "card_usage"
    assert "food1" not in listed


class MonthTapScriptTests(unittest.TestCase):
    def test_deleted_month_row_stays_on_month_and_a_claim_uses_the_same_id(self):
        script = Path(__file__).resolve().parents[1].joinpath("getrichbot", "dashboard.js").read_text(encoding="utf-8")
        start = script.index("function monthTapRow")
        fn = script[start:script.index("\nfunction ", start)]
        opened = script.split("function openMonthTransaction", 1)[1].split("\nfunction ", 1)[0]
        self.assertIn('state.monthNotice = "That transaction was deleted or changed."', opened)
        self.assertIn('state.view = "month"', opened)
        self.assertIn("state.editingId = row.id", opened)
        self.assertNotIn('kind === "expense"', opened)
        self.assertIn("scrollIntoView", opened)
        self.assertIn('state.scope = "both"', opened)
        self.assertIn('state.recentQuery = ""', opened)
        self.assertIn("state.missingCategory = false", opened)
        self.assertIn("jump !== state.monthJump", opened)
        self.assertIn('", " + monthDateLine(entry) + ", " + money(entry.amount)', script)
        node = shutil.which("node")
        if node is None:
            self.assertIn("row.id === entryId", fn)
        else:
            program = fn + """
            const recent = [{id: "aa1001", kind: "card_only"}, {id: "bb2002", kind: "expense"}];
            const claim = monthTapRow(recent, "aa1001");
            if (!claim || claim.kind !== "card_only") throw new Error("claim");
            if (monthTapRow(recent, "gone") !== null) throw new Error("deleted");
            if (monthTapRow(null, "aa1001") !== null) throw new Error("empty");
            """
            subprocess.run([node, "-e", program], check=True, capture_output=True, text=True)
        test_month_tap_keeps_a_claim_and_stays_when_the_row_is_gone()


if __name__ == "__main__":
    unittest.main()
