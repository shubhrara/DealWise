"""Shared fixtures for the Phase 2 tests: a realistic contract and a recording fake LLM."""

PAGE1 = """MASTER SERVICES AGREEMENT

This Master Services Agreement is entered into on March 1, 2024 by and between Acme Holdings Inc., a Delaware corporation ("Customer"), and Northwind Cloud Ltd. ("Vendor").

1. Term. This Agreement is effective as of March 1, 2024 and shall expire on February 28, 2027. The Agreement shall automatically renew for successive one-year terms unless either party gives ninety (90) days' written notice of non-renewal.

2. Fees and Payment. The total fees under this Agreement shall not exceed USD 240,000.00. Invoices are payable within thirty (30) days of receipt of invoice."""

PAGE2 = """3. Termination. Either party may terminate this Agreement for convenience upon sixty (60) days prior written notice, or for cause upon material breach that remains uncured.

4. Limitation of Liability. In no event shall either party's aggregate liability exceed the fees paid in the preceding twelve months.

5. Confidentiality. Each party shall keep the other party's Confidential Information confidential.

6. Governing Law. This Agreement shall be governed by the laws of the State of New York, without regard to conflict of laws. The courts of New York County shall have exclusive jurisdiction."""

PAGE3 = """7. Services. Vendor shall deliver the Services in accordance with Schedule A and shall maintain uptime of 99.9 percent.

8. Customer shall pay all undisputed invoices when due and shall notify Vendor of any dispute in writing.

Signed by the parties on the date first written above."""

SAMPLE_PAGES = [PAGE1, PAGE2, PAGE3]
CANARY = "ZEBRA-QUARTZ-7731"  # unique string used to prove text never crosses users


class FakeLLM:
    """Records every prompt it receives, returns canned replies in order (last one repeats)."""

    def __init__(self, replies, location="external", name="fake-model"):
        self.replies = list(replies)
        self.location, self.name = location, name
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
