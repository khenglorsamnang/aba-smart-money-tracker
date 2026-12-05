from abc import ABC, abstractmethod

from app.schemas import RealtimeTransactionEvent


class ABAProviderAdapter(ABC):
    @abstractmethod
    def normalize_webhook(self, payload: bytes) -> RealtimeTransactionEvent:
        """Map a documented, authorized provider payload into the internal event contract."""
        raise NotImplementedError


class NormalizedWebhookAdapter(ABAProviderAdapter):
    """Validates the app's normalized event contract; it is not an ABA payload parser."""

    def normalize_webhook(self, payload: bytes) -> RealtimeTransactionEvent:
        return RealtimeTransactionEvent.model_validate_json(payload)
