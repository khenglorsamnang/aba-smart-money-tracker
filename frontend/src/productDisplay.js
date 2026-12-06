export function getLocalizedProductField(product, field, language = "en") {
  const localizedValue = product?.[`${field}_${language}`];
  if (typeof localizedValue === "string" && localizedValue.trim()) {
    return localizedValue;
  }

  const legacyValue = product?.[field];
  if (typeof legacyValue === "string") {
    return legacyValue;
  }
  if (legacyValue && typeof legacyValue === "object") {
    return legacyValue[language]
      || legacyValue[language === "km" ? "en" : "km"]
      || Object.values(legacyValue).find((value) => typeof value === "string" && value.trim())
      || "";
  }
  return "";
}
