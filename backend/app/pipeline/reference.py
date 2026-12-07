"""Reference data shared by the generator and the transformation layer."""

# Fixed FX rates used to normalise revenue to USD (documented in METRIC_DEFINITIONS.md).
FX_TO_USD = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "INR": 0.012}

# Raw client values → canonical device_type.
DEVICE_MAP = {
    "desktop": "desktop", "web": "desktop", "pc": "desktop", "mac": "desktop", "windows": "desktop",
    "mobile": "mobile", "ios": "mobile", "android": "mobile", "iphone": "mobile", "phone": "mobile",
    "tablet": "tablet", "ipad": "tablet",
}

# Raw client values → canonical region.
REGION_MAP = {
    "north_america": "north_america", "na": "north_america", "us": "north_america", "usa": "north_america", "ca": "north_america",
    "europe": "europe", "eu": "europe", "uk": "europe", "de": "europe", "fr": "europe",
    "asia_pacific": "asia_pacific", "apac": "asia_pacific", "in": "asia_pacific", "au": "asia_pacific", "jp": "asia_pacific",
    "latin_america": "latin_america", "latam": "latin_america", "br": "latin_america", "mx": "latin_america",
}
