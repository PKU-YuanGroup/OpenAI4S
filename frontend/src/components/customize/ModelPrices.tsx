import { useEffect, useState } from "preact/hooks";
import { apiErrorText } from "../../features/customize/api";
import { usageT } from "../../features/usage/copy";
import {
  readPrices,
  savePrices,
  type PriceDraft,
  type PriceTable,
} from "../../features/usage/prices";
import { ActionStatus, Hdr, type ActionNote } from "./ui";
import "./usage.css";

const EMPTY_ROW: PriceDraft = { model: "", input: "", cached: "", output: "" };

export function draftsOf(table: PriceTable): PriceDraft[] {
  const rows = Object.entries(table.models).map(([model, price]) => ({
    model,
    input: String(price.input),
    cached: price.cached == null ? "" : String(price.cached),
    output: String(price.output),
  }));
  return rows.length ? rows : [{ ...EMPTY_ROW }];
}

/**
 * G-129: Settings -> Models -> prices, per million tokens of new input,
 * cached input and output, for the estimate on the Usage page. Nothing is
 * pre-filled: OpenAI4S does not know what a provider charges this user.
 */
export function ModelPrices() {
  const [table, setTable] = useState<PriceTable | null>(null);
  const [currency, setCurrency] = useState("USD");
  const [rows, setRows] = useState<PriceDraft[]>([{ ...EMPTY_ROW }]);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<ActionNote>(null);

  useEffect(() => {
    let alive = true;
    readPrices()
      .then((next) => {
        if (!alive) return;
        setTable(next);
        setCurrency(next.currency);
        setRows(draftsOf(next));
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  const edit = (index: number, field: keyof PriceDraft, value: string) =>
    setRows(rows.map((row, i) => (i === index ? { ...row, [field]: value } : row)));

  const save = async () => {
    setBusy(true);
    setNote(null);
    try {
      const next = await savePrices(currency, rows);
      setTable(next);
      setRows(draftsOf(next));
      setNote({ text: usageT("prices.saved") });
    } catch (e) {
      const code = (e as Error).message;
      const known = ["model", "required", "number"].includes(code);
      setNote({ text: known ? usageT("prices.problem." + code) : apiErrorText(e), err: true });
    }
    setBusy(false);
  };

  const label = (key: string, index: number) => usageT(key) + " — " + (rows[index]?.model || String(index + 1));
  return (
    <div class="model-prices" data-model-prices="">
      <Hdr title={usageT("prices.title")} sub={usageT("prices.sub")} />
      <label class="model-prices-currency">
        <span>{usageT("prices.currency")}</span>
        <input
          class="cust-input"
          value={currency}
          maxLength={3}
          autocomplete="off"
          onInput={(e) => setCurrency((e.currentTarget as HTMLInputElement).value.toUpperCase())}
        />
      </label>
      <datalist id="model-prices-known">
        {(table?.known_models || []).map((model) => (
          <option value={model} key={model} />
        ))}
      </datalist>
      <div class="usage-scroll" role="region" aria-label={usageT("prices.title")} tabIndex={0}>
        <table class="usage-table model-prices-table">
          <thead>
            <tr>
              <th scope="col">{usageT("prices.model")}</th>
              <th scope="col">{usageT("prices.input")}</th>
              <th scope="col">{usageT("prices.cached")}</th>
              <th scope="col">{usageT("prices.output")}</th>
              <th scope="col" aria-label={usageT("prices.remove")} />
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index} data-price-row={String(index)}>
                <td>
                  <input
                    class="cust-input"
                    list="model-prices-known"
                    value={row.model}
                    aria-label={usageT("prices.model") + " " + (index + 1)}
                    onInput={(e) => edit(index, "model", (e.currentTarget as HTMLInputElement).value)}
                  />
                </td>
                {(["input", "cached", "output"] as const).map((field) => (
                  <td key={field}>
                    <input
                      class="cust-input usage-price"
                      type="number"
                      min="0"
                      step="any"
                      inputMode="decimal"
                      value={row[field]}
                      placeholder={field === "cached" ? usageT("prices.cachedEmpty") : ""}
                      aria-label={label("prices." + field, index)}
                      onInput={(e) => edit(index, field, (e.currentTarget as HTMLInputElement).value)}
                    />
                  </td>
                ))}
                <td>
                  <button
                    type="button"
                    class="outline-btn small"
                    aria-label={label("prices.remove", index)}
                    onClick={() => setRows(rows.length > 1 ? rows.filter((_, i) => i !== index) : [{ ...EMPTY_ROW }])}
                  >
                    {usageT("prices.remove")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div class="model-prices-actions">
        <button type="button" class="outline-btn small" onClick={() => setRows([...rows, { ...EMPTY_ROW }])}>
          {usageT("prices.add")}
        </button>
        <button type="button" class="solid-btn small" data-action="save-prices" disabled={busy} onClick={() => void save()}>
          {usageT("prices.save")}
        </button>
      </div>
      <ActionStatus note={note} />
    </div>
  );
}
