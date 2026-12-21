"""Brand-specific conversation and action configuration."""

from dataclasses import dataclass


@dataclass(frozen=True)
class BrandConfig:
    brand_id: str
    allowed_actions: frozenset[str]
    supported_languages: frozenset[str]
    tone: str


DEFAULT_BRAND = BrandConfig(
    brand_id="default",
    allowed_actions=frozenset({
        "reattempt",
        "address",
        "rto",
        "prepaid",
        "opt_out",
    }),
    supported_languages=frozenset({
        "english",
        "hindi",
        "hinglish",
        "tamil",
    }),
    tone="polite",
)


BRANDS = {
    DEFAULT_BRAND.brand_id: DEFAULT_BRAND,
}
