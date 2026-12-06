from abc import ABC, abstractmethod


class PaymentProvider(ABC):
    @abstractmethod
    async def create_payment(self, order: dict) -> dict:
        raise NotImplementedError

    @abstractmethod
    async def get_payment_status(self, transaction_id: str) -> dict:
        raise NotImplementedError

    @abstractmethod
    def verify_callback(self, raw_body: bytes, headers: dict) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def refund_payment(self, transaction_id: str, amount: float) -> dict:
        raise NotImplementedError


class ManualPaymentProvider(PaymentProvider):
    """Safe fallback until merchant-approved ABA credentials and protocol fields are supplied."""

    async def create_payment(self, order: dict) -> dict:
        return {
            "status": "MANUAL_VERIFICATION_REQUIRED",
            "message": "Payment provider credentials are not configured.",
            "order_number": order.get("order_number"),
        }

    async def get_payment_status(self, transaction_id: str) -> dict:
        return {"status": "PENDING", "transaction_id": transaction_id}

    def verify_callback(self, raw_body: bytes, headers: dict) -> bool:
        return False

    async def refund_payment(self, transaction_id: str, amount: float) -> dict:
        return {
            "status": "MANUAL_REFUND_REQUIRED",
            "transaction_id": transaction_id,
            "amount": amount,
        }
