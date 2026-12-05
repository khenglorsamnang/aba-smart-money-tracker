import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { createConfirmationPayload, formatApiError } from "./statementApi.js";
import { consumeSseChunk, rememberEvent } from "./liveEvents.js";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8081";
const COLORS = ["#2563eb", "#10b981", "#f59e0b", "#8b5cf6", "#f43f5e"];
const SPENDING_CATEGORY_OPTIONS = [
  "Food",
  "Shopping",
  "Transportation",
  "Bills",
  "Healthcare",
  "Education",
  "Transfer",
  "Other Expenses",
];
const TEXT = {
  en: {
    title: "Money overview",
    subtitle: "Your finances, clearly separated by currency.",
    connect: "Connect securely",
    apiKey: "Transaction API key",
    period: "Reporting period",
    balance: "Verified balance",
    income: "Income",
    expenses: "Expenses",
    cashflow: "Net cash flow",
    transactions: "Transactions",
    incomeTransactions: "Income transactions",
    expenseTransactions: "Expense transactions",
    incomeExpenses: "Income vs expenses",
    categories: "Spending categories",
    recent: "Recent transactions",
    import: "Import statement",
    upload: "Upload PDF for review",
    confirm: "Confirm reviewed transactions",
    review: "Review extracted rows before confirming. Nothing is imported automatically.",
    search: "Search description",
    noBalance: "Not verified",
    allTime: "All time",
    noTransactions: "No transactions found.",
    english: "English",
    khmer: "ភាសាខ្មែរ",
    failed: "Request failed",
  },
  km: {
    title: "សង្ខេបហិរញ្ញវត្ថុ",
    subtitle: "បង្ហាញប្រាក់ចំណូល និងចំណាយតាមរូបិយប័ណ្ណដាច់ដោយឡែក។",
    connect: "ភ្ជាប់ដោយសុវត្ថិភាព",
    apiKey: "API key សម្រាប់ប្រតិបត្តិការ",
    period: "រយៈពេលរបាយការណ៍",
    balance: "សមតុល្យដែលបានផ្ទៀងផ្ទាត់",
    income: "ចំណូល",
    expenses: "ចំណាយ",
    cashflow: "លំហូរសាច់ប្រាក់សុទ្ធ",
    transactions: "ប្រតិបត្តិការ",
    incomeTransactions: "ប្រតិបត្តិការចំណូល",
    expenseTransactions: "ប្រតិបត្តិការចំណាយ",
    incomeExpenses: "ចំណូល និងចំណាយ",
    categories: "ប្រភេទចំណាយ",
    recent: "ប្រតិបត្តិការថ្មីៗ",
    import: "នាំចូលរបាយការណ៍",
    upload: "ផ្ទុក PDF ដើម្បីពិនិត្យ",
    confirm: "បញ្ជាក់ប្រតិបត្តិការដែលបានពិនិត្យ",
    review: "សូមពិនិត្យជួរទិន្នន័យមុនបញ្ជាក់។ មិនមានការនាំចូលស្វ័យប្រវត្តិទេ។",
    search: "ស្វែងរកការពិពណ៌នា",
    noBalance: "មិនទាន់បានផ្ទៀងផ្ទាត់",
    allTime: "គ្រប់ពេល",
    noTransactions: "រកមិនឃើញប្រតិបត្តិការ។",
    english: "English",
    khmer: "ភាសាខ្មែរ",
    failed: "សំណើបរាជ័យ",
  },
};

const money = (value, currency) => {
  const match = String(value ?? "0").match(/^(-?)(\d+)(?:\.(\d+))?$/);
  if (!match) return `${value} ${currency}`;
  const [, sign, whole, fraction = ""] = match;
  const exactWhole = BigInt(whole).toLocaleString();
  return `${sign}${exactWhole}.${fraction.padEnd(2, "0").slice(0, 2)} ${currency}`;
};

export default function App() {
  const [apiKey, setApiKey] = useState("");
  const [connected, setConnected] = useState(false);
  const [streamStatus, setStreamStatus] = useState("disconnected");
  const [period, setPeriod] = useState("all");
  const [currency, setCurrency] = useState("USD");
  const [language, setLanguage] = useState("en");
  const [dark, setDark] = useState(false);
  const [report, setReport] = useState(null);
  const [balances, setBalances] = useState({});
  const [transactions, setTransactions] = useState([]);
  const [transactionPageInfo, setTransactionPageInfo] = useState({
    page: 1,
    limit: 25,
    total: 0,
    total_pages: 0,
  });
  const [page, setPage] = useState(1);
  const [sortBy, setSortBy] = useState("occurred_at");
  const [sortOrder, setSortOrder] = useState("desc");
  const [cashflow, setCashflow] = useState([]);
  const [search, setSearch] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [directionFilter, setDirectionFilter] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState(null);
  const [editedRows, setEditedRows] = useState([]);
  const [accountId, setAccountId] = useState("");
  const confirmInFlight = useRef(false);
  const loadDashboardRef = useRef(null);
  const seenStreamEvents = useRef({ ids: new Set(), order: [] });
  const t = TEXT[language];

  const request = useCallback(
    async (path, options = {}) => {
      const headers = new Headers(options.headers || {});
      if (apiKey) headers.set("X-API-Key", apiKey);
      if (options.body && !(options.body instanceof FormData)) {
        headers.set("Content-Type", "application/json");
      }
      const response = await fetch(`${API_BASE}${path}`, { ...options, headers });
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw new Error(formatApiError(detail.detail, response.status, t.failed));
      }
      return response.json();
    },
    [apiKey, t.failed],
  );

  const loadDashboard = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      const summaryQuery = new URLSearchParams({ period, currency });
      const transactionQuery = new URLSearchParams({
        page: String(page),
        limit: "25",
        currency,
        sort_by: sortBy,
        sort_order: sortOrder,
      });
      const cashflowQuery = new URLSearchParams({ period, currency });
      if (search.trim()) transactionQuery.set("search", search.trim());
      if (categoryFilter) transactionQuery.set("category", categoryFilter);
      if (directionFilter) transactionQuery.set("direction", directionFilter);
      if (dateFrom) {
        summaryQuery.set("start_date", dateFrom);
        transactionQuery.set("start_date", dateFrom);
        cashflowQuery.set("start_date", dateFrom);
      }
      if (dateTo) {
        summaryQuery.set("end_date", dateTo);
        transactionQuery.set("end_date", dateTo);
        cashflowQuery.set("end_date", dateTo);
      }
      const [nextReport, nextTransactions, nextBalances, nextCashflow] =
        await Promise.all([
          request(`/api/v1/dashboard/summary?${summaryQuery}`),
          request(`/api/v1/transactions?${transactionQuery}`),
          request(`/api/v1/balance?currency=${currency}`),
          request(`/api/v1/dashboard/cashflow?${cashflowQuery}`),
        ]);
      setReport(nextReport);
      setTransactions(nextTransactions.items || []);
      setTransactionPageInfo(nextTransactions);
      setBalances(nextBalances.balances || nextReport.verified_balances || {});
      setCashflow(nextCashflow.series || []);
      setConnected(true);
    } catch (reason) {
      setError(reason.message);
      setConnected(false);
    } finally {
      setBusy(false);
    }
  }, [
    categoryFilter,
    currency,
    dateFrom,
    dateTo,
    directionFilter,
    page,
    period,
    request,
    search,
    sortBy,
    sortOrder,
  ]);
  loadDashboardRef.current = loadDashboard;

  useEffect(() => {
    if (connected) loadDashboard();
  }, [connected, loadDashboard]);

  useEffect(() => {
    if (!connected || !apiKey) {
      setStreamStatus("disconnected");
      return undefined;
    }
    let stopped = false;
    let controller;
    let retryDelay = 1000;

    async function connectToEvents() {
      while (!stopped) {
        controller = new AbortController();
        try {
          setStreamStatus("connecting");
          const response = await fetch(`${API_BASE}/api/v1/dashboard/events`, {
            headers: {
              Accept: "text/event-stream",
              "X-API-Key": apiKey,
            },
            signal: controller.signal,
          });
          if (!response.ok || !response.body) {
            throw new Error(`Live updates unavailable (${response.status})`);
          }
          setStreamStatus("live");
          retryDelay = 1000;
          await loadDashboardRef.current?.();

          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          while (!stopped) {
            const { done, value } = await reader.read();
            if (done) break;
            const parsed = consumeSseChunk(buffer, decoder.decode(value, { stream: true }));
            buffer = parsed.buffer;
            for (const event of parsed.messages) {
              if (
                event.event === "transaction"
                && rememberEvent(seenStreamEvents.current, event.id)
              ) {
                await loadDashboardRef.current?.();
              }
            }
          }
        } catch (reason) {
          if (stopped || reason.name === "AbortError") break;
        }
        if (stopped) break;
        setStreamStatus("reconnecting");
        await new Promise((resolve) => setTimeout(resolve, retryDelay));
        retryDelay = Math.min(retryDelay * 2, 30000);
      }
    }

    connectToEvents();
    return () => {
      stopped = true;
      controller?.abort();
    };
  }, [apiKey, connected]);

  const values = report?.currencies?.[currency];
  const chartData = useMemo(
    () =>
      cashflow
        .filter((entry) => entry.currency === currency)
        .map((entry) => ({
          label: entry.period,
          Income: Number(entry.income),
          Expenses: Number(entry.expense),
          Net: Number(entry.net),
          transaction_count: entry.transaction_count,
        })),
    [cashflow, currency],
  );
  const categoryData = useMemo(
    () =>
      Object.entries(values?.spending_categories || {}).map(([name, amount]) => ({
        name,
        value: Number(amount),
      })),
    [values],
  );
  const visibleTransactions = transactions;

  async function connect(event) {
    event.preventDefault();
    if (!apiKey.trim()) {
      setError("Enter the API key configured in the backend .env file.");
      return;
    }
    setConnected(true);
  }

  async function uploadStatement(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    setBusy(true);
    setError("");
    setSuccess("");
    try {
      const data = await request("/api/v1/statements/upload", {
        method: "POST",
        body: (() => {
          const form = new FormData();
          form.append("file", file);
          return form;
        })(),
      });
      if (data.status === "duplicate_upload") {
        setError(`This PDF was already reviewed as import ${data.statement_id}.`);
        return;
      }
      setPreview(data);
      setEditedRows(data.transactions || []);
      setAccountId(data.account_id || "");
    } catch (reason) {
      setError(reason.message);
    } finally {
      setBusy(false);
      event.target.value = "";
    }
  }

  function editRow(index, key, value) {
    setEditedRows((rows) =>
      rows.map((row, rowIndex) =>
        rowIndex === index ? { ...row, [key]: value } : row,
      ),
    );
  }

  async function saveCategory(transactionId, category) {
    if (!category.trim()) return;
    try {
      await request(`/api/v1/transactions/${encodeURIComponent(transactionId)}`, {
        method: "PATCH",
        body: JSON.stringify({ category }),
      });
    } catch (reason) {
      setError(reason.message);
      await loadDashboard();
    }
  }

  async function confirmImport() {
    if (!preview || !editedRows.length || confirmInFlight.current) return;
    confirmInFlight.current = true;
    setBusy(true);
    setError("");
    setSuccess("");
    try {
      const result = await request(`/api/v1/statements/${preview.statement_id}/confirm`, {
        method: "POST",
        body: JSON.stringify(createConfirmationPayload(editedRows, accountId)),
      });
      setPreview(null);
      setEditedRows([]);
      const confirmationMessage = result.status === "already_confirmed"
        ? `This statement was already confirmed (${result.imported_count} transaction(s)).`
        : `Statement confirmed: ${result.imported_count} imported; ${result.duplicate_count} duplicate(s) skipped.`;
      setSuccess(
        result.balance_verification_status === "verified"
          ? `${confirmationMessage} Closing balance verified for ${accountId.trim()}.`
          : accountId.trim()
            ? `${confirmationMessage} Balance was not marked verified (${result.balance_verification_status}).`
            : confirmationMessage,
      );
      await loadDashboard();
    } catch (reason) {
      setError(reason.message);
    } finally {
      confirmInFlight.current = false;
      setBusy(false);
    }
  }

  async function exportCSV() {
    setBusy(true);
    setError("");
    setSuccess("");
    try {
      const query = new URLSearchParams({
        limit: "200",
        currency,
        sort_by: sortBy,
        sort_order: sortOrder,
      });
      if (search.trim()) query.set("search", search.trim());
      if (categoryFilter) query.set("category", categoryFilter);
      if (directionFilter) query.set("direction", directionFilter);
      if (dateFrom) query.set("start_date", dateFrom);
      if (dateTo) query.set("end_date", dateTo);
      let firstPage = await request(`/api/v1/transactions?page=1&${query}`);
      const rowsToExport = [...firstPage.items];
      for (let exportPage = 2; exportPage <= firstPage.total_pages; exportPage += 1) {
        const pageQuery = new URLSearchParams(query);
        pageQuery.set("page", String(exportPage));
        const nextPage = await request(`/api/v1/transactions?${pageQuery}`);
        rowsToExport.push(...nextPage.items);
      }
      const rows = [transactionExportHeaders, ...rowsToExport.map(transactionExportRow)];
    const csv = rows
      .map((row) =>
        row
          .map((field) => {
            const value = String(field ?? "");
            const safeValue = /^[\t\r ]*[=+\-@]/.test(value) ? `'${value}` : value;
            return `"${safeValue.replaceAll('"', '""')}"`;
          })
          .join(","),
      )
      .join("\r\n");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    link.download = "aba-transactions.csv";
    link.click();
      URL.revokeObjectURL(link.href);
      setSuccess(`Exported ${rowsToExport.length} matching transaction(s).`);
    } catch (reason) {
      setError(reason.message);
    } finally {
      setBusy(false);
    }
    setTimeout(() => URL.revokeObjectURL(link.href), 0);
  }

  if (!connected) {
    return (
      <main className="login-shell">
        <form className="login-card" onSubmit={connect}>
          <div className="brand-mark">₭</div>
          <p className="eyebrow">PERSONAL FINANCE</p>
          <h1>ABA Smart Money</h1>
          <p className="muted">
            Connect to your local tracker. The API key remains in memory and is not saved by this page.
          </p>
          <label htmlFor="api-key">{t.apiKey}</label>
          <input
            id="api-key"
            autoComplete="off"
            type="password"
            value={apiKey}
            onChange={(event) => setApiKey(event.target.value)}
            placeholder="Paste your local API key"
          />
          {error && <p className="error">{error}</p>}
          <button className="primary full" type="submit">{t.connect}</button>
        </form>
      </main>
    );
  }

  return (
    <main className={dark ? "app-shell dark" : "app-shell"}>
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark small">₭</div>
          <div>
            <strong>ABA Smart Money</strong>
            <span>PRIVATE TRACKER</span>
          </div>
        </div>
        <div className="toolbar">
          <span className={`stream-status ${streamStatus}`} role="status">
            {streamStatus === "live" ? "Live updates" : streamStatus}
          </span>
          <select aria-label="Currency" value={currency} onChange={(event) => { setCurrency(event.target.value); setPage(1); }}>
            <option>USD</option><option>KHR</option>
          </select>
          <select aria-label={t.period} value={period} onChange={(event) => { setPeriod(event.target.value); setPage(1); }}>
            <option value="all">{t.allTime}</option>
            <option value="today">Today</option><option value="week">Week</option>
            <option value="month">Month</option><option value="year">Year</option>
          </select>
          <button className="icon-button" onClick={() => setLanguage(language === "en" ? "km" : "en")}>
            {language === "en" ? t.khmer : t.english}
          </button>
          <button className="icon-button" aria-label="Toggle theme" onClick={() => setDark(!dark)}>
            {dark ? "☀" : "☾"}
          </button>
          <button className="icon-button" onClick={() => { setConnected(false); setApiKey(""); }}>
            Disconnect
          </button>
        </div>
      </header>

      <section className="page-heading">
        <div>
          <p className="eyebrow">FINANCIAL SUMMARY</p>
          <h1>{t.title}</h1>
          <p className="muted">{t.subtitle}</p>
        </div>
        <button className="secondary" onClick={loadDashboard} disabled={busy}>
          {busy ? "Refreshing…" : "Refresh"}
        </button>
      </section>

      {error && <div className="notice error">{error}</div>}
      {success && <div className="notice success" role="status">{success}</div>}

      <section className="metric-grid">
        <Metric
          loading={busy && !report}
          title={t.balance}
          value={
            balances[currency]?.verified && typeof balances[currency]?.amount === "string"
              ? money(balances[currency].amount, currency)
              : t.noBalance
          }
          icon="◈"
        />
        <Metric loading={busy && !report} title={t.income} value={values ? money(values.income, currency) : "—"} icon="↗" tone="green" />
        <Metric loading={busy && !report} title={t.expenses} value={values ? money(values.expense, currency) : "—"} icon="↘" tone="red" />
        <Metric loading={busy && !report} title={t.cashflow} value={values ? money(values.net, currency) : "—"} icon="⇄" />
        <Metric loading={busy && !report} title={t.transactions} value={values?.transaction_count ?? 0} icon="▤" />
        <Metric loading={busy && !report} title={t.incomeTransactions} value={values?.income_count ?? 0} icon="↗" tone="green" />
        <Metric loading={busy && !report} title={t.expenseTransactions} value={values?.expense_count ?? 0} icon="↘" tone="red" />
      </section>

      <section className="content-grid">
        <article className="panel chart-panel">
          <div className="panel-heading">
          <div><h2>{t.incomeExpenses}</h2><p className="muted">{currency} · {period === "all" ? t.allTime : period}</p></div>
          </div>
          {chartData.length ? <div className="chart">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--line)" />
                <XAxis dataKey="label" tick={{ fill: "var(--muted)", fontSize: 12 }} />
                <YAxis tick={{ fill: "var(--muted)", fontSize: 12 }} />
                <Tooltip formatter={(value) => money(value, currency)} />
                <Bar dataKey="Income" fill="#16A34A" radius={[5, 5, 0, 0]} />
                <Bar dataKey="Expenses" fill="#EF4444" radius={[5, 5, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div> : <div className="empty-chart">No eligible transactions in this period</div>}
        </article>
        <article className="panel chart-panel">
          <div className="panel-heading"><div><h2>{t.categories}</h2><p className="muted">{currency} · {period}</p></div></div>
          {categoryData.length ? (
            <div className="pie-layout">
              <ResponsiveContainer width="100%" height={230}>
                <PieChart>
                  <Pie data={categoryData} dataKey="value" nameKey="name" innerRadius={55} outerRadius={88} paddingAngle={3}>
                    {categoryData.map((entry, index) => <Cell key={entry.name} fill={COLORS[index % COLORS.length]} />)}
                  </Pie>
                  <Tooltip formatter={(value) => money(value, currency)} />
                </PieChart>
              </ResponsiveContainer>
              <div className="legend">
                {categoryData.map((item, index) => (
                  <div key={item.name}><i style={{ background: COLORS[index % COLORS.length] }} />{item.name}<b>{money(item.value, currency)}</b></div>
                ))}
              </div>
            </div>
          ) : <div className="empty-chart">No expenses in this period</div>}
        </article>
      </section>

      <section className="panel trend-panel">
        <div className="panel-heading"><div><h2>Financial trends</h2><p className="muted">{currency} · {period === "all" ? t.allTime : period}</p></div></div>
        {chartData.length ? (
          <div className="chart">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--line)" />
                <XAxis dataKey="label" tick={{ fill: "var(--muted)", fontSize: 12 }} />
                <YAxis yAxisId="money" tick={{ fill: "var(--muted)", fontSize: 12 }} />
                <YAxis yAxisId="volume" orientation="right" allowDecimals={false} tick={{ fill: "var(--muted)", fontSize: 12 }} />
                <Tooltip formatter={(value, name) => name === "Transactions" ? value : money(value, currency)} />
                <Line yAxisId="money" type="monotone" dataKey="Income" stroke="#16A34A" dot={false} />
                <Line yAxisId="money" type="monotone" dataKey="Expenses" stroke="#EF4444" dot={false} />
                <Line yAxisId="money" type="monotone" dataKey="Net" stroke="#2563eb" dot={false} />
                <Line yAxisId="volume" type="monotone" dataKey="transaction_count" name="Transactions" stroke="#8b5cf6" dot={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        ) : <div className="empty-chart">No eligible transactions in this period</div>}
      </section>

      <section className="panel transactions-panel">
        <div className="panel-heading wrap">
          <div><h2>{t.recent}</h2><p className="muted">Search, filter, sort and export authorized records</p></div>
          <div className="table-actions">
            <input aria-label={t.search} placeholder="Search description or reference" value={search} onChange={(event) => { setSearch(event.target.value); setPage(1); }} />
            <select aria-label="Direction" value={directionFilter} onChange={(event) => { setDirectionFilter(event.target.value); setPage(1); }}>
              <option value="">All directions</option><option value="income">Income</option><option value="expense">Expense</option>
            </select>
            <select aria-label="Category" value={categoryFilter} onChange={(event) => { setCategoryFilter(event.target.value); setPage(1); }}>
              <option value="">All categories</option>
              {SPENDING_CATEGORY_OPTIONS.map((item) => <option key={item}>{item}</option>)}
              {[...new Set(transactions.map((item) => item.category).filter((item) => item && !SPENDING_CATEGORY_OPTIONS.includes(item)))].map((item) => <option key={item}>{item}</option>)}
            </select>
            <input aria-label="Date from" type="date" value={dateFrom} onChange={(event) => { setDateFrom(event.target.value); setPage(1); }} />
            <input aria-label="Date to" type="date" value={dateTo} onChange={(event) => { setDateTo(event.target.value); setPage(1); }} />
            <select aria-label="Sort field" value={sortBy} onChange={(event) => { setSortBy(event.target.value); setPage(1); }}>
              <option value="occurred_at">Date</option><option value="amount">Amount</option>
            </select>
            <select aria-label="Sort order" value={sortOrder} onChange={(event) => { setSortOrder(event.target.value); setPage(1); }}>
              <option value="desc">Descending</option><option value="asc">Ascending</option>
            </select>
            <button className="secondary" onClick={exportCSV} disabled={busy || !transactions.length}>Export CSV</button>
          </div>
        </div>
        <div className="table-scroll">
          <table>
            <thead><tr><th>Date</th><th>Description</th><th>Direction</th><th>Category</th><th>Reference</th><th>Currency</th><th>Amount</th></tr></thead>
            <tbody>
              {visibleTransactions.length ? visibleTransactions.map((transaction) => (
                <tr key={transaction.transaction_id}>
                  <td>{new Date(transaction.occurred_at).toLocaleDateString(undefined, { timeZone: "Asia/Phnom_Penh" })}</td>
                  <td><strong>{transaction.description}</strong><small>{(transaction.verification_status || "unverified").replaceAll("_", " ")}</small></td>
                  <td className={transaction.direction === "income" ? "positive" : "negative"}>{transaction.direction}</td>
                  <td>
                    <input
                      className="category-edit"
                      aria-label="Correct category"
                      value={transaction.category || ""}
                      onChange={(event) =>
                        setTransactions((rows) =>
                          rows.map((row) =>
                            row.transaction_id === transaction.transaction_id
                              ? { ...row, category: event.target.value }
                              : row,
                          ),
                        )
                      }
                      onBlur={(event) => saveCategory(transaction.transaction_id, event.target.value)}
                    />
                  </td>
                  <td className="reference">{transaction.reference_number || transaction.transaction_id}</td>
                  <td>{transaction.currency}</td>
                  <td className={transaction.direction === "income" ? "amount positive" : "amount negative"}>
                    {transaction.direction === "income" ? "+" : "-"}{money(transaction.amount, transaction.currency)}
                  </td>
                </tr>
              )) : <tr><td colSpan="7" className="empty-row">{busy ? "Loading transactions…" : t.noTransactions}</td></tr>}
            </tbody>
          </table>
        </div>
        <div className="table-pagination">
          <span>{transactionPageInfo.total} transaction(s) · Page {page} of {Math.max(transactionPageInfo.total_pages, 1)}</span>
          <div>
            <button className="secondary" onClick={() => setPage((current) => Math.max(current - 1, 1))} disabled={busy || page <= 1}>Previous</button>
            <button className="secondary" onClick={() => setPage((current) => Math.min(current + 1, transactionPageInfo.total_pages))} disabled={busy || page >= transactionPageInfo.total_pages}>Next</button>
          </div>
        </div>
      </section>

      <section className="panel import-panel">
        <div className="panel-heading wrap">
          <div><h2>{t.import}</h2><p className="muted">{t.review}</p></div>
          <label className="primary upload-button">
            {t.upload}
            <input type="file" accept="application/pdf,.pdf" onChange={uploadStatement} disabled={busy} />
          </label>
        </div>
        {preview && (
          <div className="preview">
            <div className="notice">
              <strong>Preview only · {preview.transactions.length} candidate row(s)</strong>
              <p>{preview.warnings.join(" ") || "Check every row, then confirm to save."}</p>
              {preview.reconciliation?.status && <small>Balance reconciliation: {preview.reconciliation.status}</small>}
            </div>
            <label className="account-label">
              Account label for verified balance (optional)
              <input
                aria-label="Account label for verified balance"
                maxLength={120}
                value={accountId}
                onChange={(event) => setAccountId(event.target.value)}
                placeholder="e.g. ABA checking"
              />
              <small>Only a reconciled statement can update this account’s verified balance. Do not enter credentials.</small>
            </label>
            <div className="table-scroll">
              <table>
                <thead><tr><th>Date</th><th>Description</th><th>Direction</th><th>Amount</th><th>Category override</th><th>Review status</th></tr></thead>
                <tbody>
                  {editedRows.map((row, index) => (
                    <tr key={row.transaction_id}>
                      <td>{new Date(row.occurred_at).toLocaleString(undefined, { timeZone: "Asia/Phnom_Penh" })}</td>
                      <td><input value={row.description} onChange={(event) => editRow(index, "description", event.target.value)} /></td>
                      <td>{row.direction}</td>
                      <td>{money(row.amount, row.currency)}</td>
                      <td><input placeholder="Auto-classify" value={row.category || ""} onChange={(event) => editRow(index, "category", event.target.value)} /></td>
                      <td>{row.needs_manual_review ? "OCR review required" : "Unverified · review"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="preview-actions">
              <button className="secondary" onClick={() => { setPreview(null); setEditedRows([]); }}>Discard preview</button>
              <button className="primary" onClick={confirmImport} disabled={busy || !editedRows.length}>
                {busy ? "Confirming…" : t.confirm}
              </button>
            </div>
          </div>
        )}
      </section>

      <footer>Private local tracker · USD and KHR are never combined · No ABA account connection</footer>
    </main>
  );
}

const transactionExportHeaders = [
  "Date",
  "Direction",
  "Amount",
  "Currency",
  "Description",
  "Category",
  "Reference",
];

function transactionExportRow(transaction) {
  return [
    transaction.occurred_at,
    transaction.direction,
    transaction.amount,
    transaction.currency,
    transaction.description,
    transaction.category,
    transaction.reference_number || transaction.transaction_id,
  ];
}

function Metric({ title, value, icon, tone = "", loading = false }) {
  return (
    <article className="metric-card">
      <div className="metric-top"><span>{title}</span><i className={tone}>{icon}</i></div>
      <strong>{loading ? <span className="skeleton" aria-label="Loading" /> : value}</strong>
    </article>
  );
}
