// OpenAI Standard Codex credits per million tokens (input, cached input, output).
// https://help.openai.com/en/articles/11481834 — verified 2026-12-23.
// The median ratio needs no assumed cache hit rate or input/output mix.
const prices = {
  'gpt-6.3-astra': [200, 10, 1000],
  'gpt-6.2-astra': [200, 10, 1000],
  'gpt-6.2-sol': [50, 2.5, 250],
  'gpt-6.1-terra': [25, 1.25, 125],
  'gpt-6.1-sol': [50, 2.5, 250],
  'gpt-6-astra': [250, 25, 1250],
  'gpt-6-sol': [50, 5, 250],
  'gpt-6-luna': [2.5, 0.25, 12.5],
  'gpt-5.6-luna': [5, 0.5, 30]
};

export const SCALE = 100;
const base = prices['gpt-6.2-sol'];
export const rates = Object.freeze(Object.fromEntries(Object.entries(prices).map(([id, price]) => {
  const units = price.map((n, i) => n * SCALE / base[i]).sort((a,b) => a - b)[1];
  if (!Number.isSafeInteger(units) || units <= 0) throw new Error('Invalid model rate');
  return [id, units];
})));

export function pricedCatalog(catalog, demo) {
  if (!catalog) return demo ? null : [];
  return catalog.flatMap(item => {
    if (!Object.hasOwn(rates, item.id)) return demo ? [item] : [];
    return [{ ...item, name: item.name.replace(/-(Astra|Sol|Luna|Terra)$/i, ' $1'),
      multiplier: rates[item.id] / SCALE }];
  });
}
