# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""The osprey kit's hfmodem selection and setup receipt."""
from single_impl.hfmodem import Kit

KIT = Kit('osprey')
RECEIPT = KIT.receipt
setup, validate, selection, descriptor = KIT.setup, KIT.validate, KIT.selection, KIT.descriptor
