# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""The hfmodem-aether kit's hfmodem selection and setup receipt."""
from single_impl.hfmodem import Kit

KIT = Kit('hfmodem-aether')
RECEIPT = KIT.receipt
setup, validate, selection, descriptor = KIT.setup, KIT.validate, KIT.selection, KIT.descriptor
