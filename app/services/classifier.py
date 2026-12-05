from dataclasses import dataclass


DEFAULT_RULES = {
    "Salary": ["salary", "payroll", "wage"],
    "Bank Transfer In": ["transfer received", "incoming transfer", "credit transfer"],
    "Bank Transfer Out": ["transfer sent", "outgoing transfer", "debit transfer"],
    "Shopping": ["shopping", "retail", "marketplace"],
    "Food & Drinks": ["restaurant", "food", "cafe", "coffee", "meal"],
    "Transportation": ["transport", "taxi", "ride", "fuel", "parking"],
    "Bills": ["utility", "electricity", "water bill", "internet bill"],
    "Subscription": ["subscription", "monthly plan", "membership"],
    "ATM Withdrawal": ["atm withdrawal", "cash withdrawal"],
    "Cash Deposit": ["cash deposit"],
    "Online Payment": ["online payment", "e-commerce", "payment gateway"],
}


@dataclass(frozen=True)
class Classification:
    category: str
    confidence: float
    reason: str


def classify_transaction(
    description: str,
    direction: str,
    user_category: str | None = None,
    keyword_rules: dict[str, list[str]] | None = None,
) -> Classification:
    if user_category:
        return Classification(user_category, 1.0, "User-selected category")

    rules = {**DEFAULT_RULES, **(keyword_rules or {})}
    normalized = description.casefold()
    for category, keywords in rules.items():
        if category in {"Salary", "Bank Transfer In", "Cash Deposit", "Other Income"} and direction != "income":
            continue
        if category in {
            "Bank Transfer Out",
            "Shopping",
            "Food & Drinks",
            "Transportation",
            "Bills",
            "Subscription",
            "ATM Withdrawal",
            "Online Payment",
            "Other Expense",
        } and direction != "expense":
            continue
        if any(keyword.casefold() in normalized for keyword in keywords):
            return Classification(category, 0.85, "Description matched a category keyword")

    fallback = "Other Income" if direction == "income" else "Other Expense"
    return Classification(fallback, 0.3, "No configured keyword matched")
