"""Validator protocol adapters grouped by implementation responsibility."""

from __future__ import annotations

from skilllint.validators.content import (
    ComplexityValidator,
    DescriptionValidator,
    MarkdownProseValidator,
    MarkdownTokenCounter,
)
from skilllint.validators.frontmatter import FrontmatterValidator, NameFormatValidator
from skilllint.validators.hooks import HookValidator
from skilllint.validators.plugins import (
    PluginLinkEscapeValidator,
    PluginRegistrationValidator,
    PluginSourceBudgetValidator,
    PluginStructureValidator,
)
from skilllint.validators.rule_series import (
    AsSeriesValidator,
    InternalLinkValidator,
    NamespaceReferenceValidator,
    ProgressiveDisclosureValidator,
)
from skilllint.validators.symlinks import SymlinkTargetValidator

__all__ = [
    "AsSeriesValidator",
    "ComplexityValidator",
    "DescriptionValidator",
    "FrontmatterValidator",
    "HookValidator",
    "InternalLinkValidator",
    "MarkdownProseValidator",
    "MarkdownTokenCounter",
    "NameFormatValidator",
    "NamespaceReferenceValidator",
    "PluginLinkEscapeValidator",
    "PluginRegistrationValidator",
    "PluginSourceBudgetValidator",
    "PluginStructureValidator",
    "ProgressiveDisclosureValidator",
    "SymlinkTargetValidator",
]
