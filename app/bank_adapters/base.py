from abc import ABC, abstractmethod


class BankStatementAdapter(ABC):
    name: str

    @abstractmethod
    def parse(self, tables: list[list[list[str]]], text: str) -> dict:
        raise NotImplementedError
