"""Decides which Amazon.de product, if any, an eBay listing sells."""

from .matcher import ProductMatcher, create_matcher

__all__ = ["ProductMatcher", "create_matcher"]
