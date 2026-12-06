"""Phase 2: contract intelligence (document ingestion, structured extraction with evidence,
risk screening, and contract-scoped question answering).

Design rules, enforced in code and tests:
  * a value is only 'evidence_found' if a verbatim excerpt supporting it exists in the stored text;
  * information that cannot be found is stored as 'not_found', never guessed;
  * everything is scoped to ONE contract and authorised through the contract's visibility;
  * nothing is sent to a language model unless the user explicitly chooses AI-assisted mode;
  * output is decision support, not legal advice.
"""

DISCLAIMER = (
    "Automated screening to help you review a contract. It can miss clauses and misread text, "
    "and it is not legal advice. Check the cited source text and consult a qualified lawyer "
    "before relying on it."
)
