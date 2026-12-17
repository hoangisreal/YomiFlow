"""Secret storage for API keys and OAuth tokens (ADR-0010).

Backends: the OS keyring, an encrypted vault file unlocked by a master password, or RAM only.
Never a silent downgrade to plaintext.
"""
