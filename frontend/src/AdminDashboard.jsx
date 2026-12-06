import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Archive, BarChart3, Bell, Boxes, Check, ChevronLeft, ChevronRight, ClipboardList,
  CreditCard, LayoutDashboard, Layers, LogOut, Menu, Package, Plus, Search, Settings, Shield,
  Tags, Ticket, Truck, Users, X,
} from "lucide-react";
import {
  Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from "recharts";
import { api, parsePageResponse } from "./api.js";

const navigation = [
  ["overview", "Overview", LayoutDashboard, "reports.read"],
  ["products", "Products", Package, "products.read"],
  ["collections", "Collections", Layers, "products.read"],
  ["variants", "Variants", Boxes, "products.read"],
  ["categories", "Categories", Tags, "categories.read"],
  ["inventory", "Inventory", Boxes, "inventory.read"],
  ["orders", "Orders", ClipboardList, "orders.read"],
  ["payments", "Payments", CreditCard, "payments.read"],
  ["customers", "Customers", Users, "customers.read"],
  ["coupons", "Coupons", Ticket, "coupons.read"],
  ["shipping", "Shipping", Truck, "shipping.read"],
  ["reports", "Reports", BarChart3, "reports.read"],
  ["staff", "Staff", Shield, "staff.read"],
  ["settings", "Settings", Settings, "settings.manage"],
];

const sections = ["PENDING", "CONFIRMED", "PROCESSING", "PACKED", "SHIPPED", "COMPLETED", "REJECTED"];
const orderNext = {
  PENDING: ["CONFIRMED", "REJECTED"],
  CONFIRMED: ["PROCESSING", "REJECTED"],
  PROCESSING: ["PACKED", "SHIPPED"],
  PACKED: ["SHIPPED"],
  SHIPPED: ["COMPLETED"],
};

function money(value, currency = "USD") {
  const amount = Number(value || 0);
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(amount);
}

function readable(value) {
  return String(value || "").replaceAll("_", " ").toLowerCase().replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function date(value) {
  return value ? new Date(value).toLocaleString() : "—";
}

function csvCell(value) {
  const text = String(value ?? "");
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text;
  return `"${safe.replaceAll('"', '""')}"`;
}

function downloadSalesCsv(report) {
  const rows = [
    ["All Fashion sales report", report.period],
    ["Timezone", report.timezone],
    ["Revenue", report.revenue],
    ["Paid orders", report.paid_orders],
    ["Total orders", report.total_orders],
    ["Pending payments", report.pending_payments],
    ["Average order value", report.average_order_value],
    [],
    ["Date", "Revenue", "Orders"],
    ...(report.revenue_series || []).map((item) => [item.date, item.revenue, item.orders]),
    [],
    ["Best-selling product", "Units sold"],
    ...(report.best_sellers || []).map((item) => [item.name, item.quantity]),
  ];
  const csv = rows.map((row) => row.map(csvCell).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob([`\uFEFF${csv}`], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `all-fashion-sales-${report.period || "report"}.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

function allowed(admin, permission) {
  return admin?.permissions?.includes("*") || admin?.permissions?.includes(permission);
}

function StatCard({ label, value, detail }) {
  return <article className="admin-stat"><span>{label}</span><strong>{value}</strong>{detail && <small>{detail}</small>}</article>;
}

function DataTable({ headers, children }) {
  return <div className="admin-table-scroll"><table className="admin-table"><thead><tr>{headers.map((header) => <th key={header}>{header}</th>)}</tr></thead><tbody>{children}</tbody></table></div>;
}

function EmptyRow({ colSpan, children = "No records found." }) {
  return <tr><td className="admin-empty" colSpan={colSpan}>{children}</td></tr>;
}

function QueryError({ query }) {
  return <div className="admin-state admin-state-error" role="alert">
    <span>{query.error?.message || "The request failed."}</span>
    <button className="admin-secondary" onClick={() => query.refetch()}>Retry</button>
  </div>;
}

function Field({ label, children }) {
  return <label className="admin-field"><span>{label}</span>{children}</label>;
}

function AdminForm({ title, onSubmit, children, submitLabel = "Save" }) {
  return <form className="admin-form" onSubmit={onSubmit}><h3>{title}</h3><div className="admin-form-grid">{children}</div><button className="admin-primary" type="submit"><Plus size={16}/>{submitLabel}</button></form>;
}

function ProductForm({ product, categories, collections, canPublish, pending, onSave, onCancel }) {
  const [variants, setVariants] = useState(() => product?.variants?.length
    ? product.variants.map((variant) => ({
      sku: variant.sku || "",
      size: variant.size || "",
      color: variant.color || "",
      stock: variant.stock ?? 0,
      price_adjustment: variant.price_adjustment ?? 0,
    }))
    : [{ sku: "", size: "", color: "", stock: 0, price_adjustment: 0 }]);
  const [formError, setFormError] = useState("");

  function updateVariant(index, field, value) {
    setVariants((current) => current.map((variant, rowIndex) => (
      rowIndex === index ? { ...variant, [field]: value } : variant
    )));
  }

  function handleSubmit(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const basePrice = Number(form.get("base_price"));
    const salePriceText = String(form.get("sale_price") || "").trim();
    const salePrice = salePriceText ? Number(salePriceText) : null;
    if (salePrice !== null && salePrice > basePrice) {
      setFormError("Sale price must not exceed the base price.");
      return;
    }
    if (!product && variants.some((variant) => !variant.sku.trim() || !variant.size.trim() || !variant.color.trim())) {
      setFormError("Every variant needs a SKU, size, and color.");
      return;
    }
    setFormError("");
    const body = {
      name_en: form.get("name_en"),
      name_km: form.get("name_km"),
      description_en: form.get("description_en") || "",
      description_km: form.get("description_km") || "",
      category_id: form.get("category_id"),
      collection_id: form.get("collection_id") || null,
      images: String(form.get("images") || "").split(/\r?\n/).map((url) => url.trim()).filter(Boolean),
      base_price: basePrice,
      sale_price: salePrice,
      currency: form.get("currency"),
      low_stock_threshold: Number(form.get("threshold")),
      featured: form.get("featured") === "true",
    };
    if (canPublish) body.status = form.get("status");
    if (!product) {
      body.slug = form.get("slug") || null;
      body.variants = variants.map((variant) => ({
        ...variant,
        stock: Number(variant.stock),
        price_adjustment: Number(variant.price_adjustment || 0),
      }));
    }
    onSave(body);
  }

  return <form className="admin-form" onSubmit={handleSubmit}>
    <div className="admin-form-title-row"><h3>{product ? `Edit ${product.name_en}` : "Add product"}</h3>{onCancel && <button type="button" className="admin-icon" onClick={onCancel} aria-label="Close product editor"><X size={16}/></button>}</div>
    <div className="admin-form-grid">
      <Field label="Product name (English)"><input name="name_en" defaultValue={product?.name_en || ""} required maxLength="200"/></Field>
      <Field label="Product name (Khmer)"><input name="name_km" defaultValue={product?.name_km || ""} required maxLength="200"/></Field>
      <Field label="Category"><select name="category_id" defaultValue={product?.category_id || ""} required><option value="" disabled>Select category</option>{categories.filter((item) => item.status === "active").map((item) => <option key={item._id} value={item._id}>{item.name_en}</option>)}</select></Field>
      <Field label="Collection"><select name="collection_id" defaultValue={product?.collection_id || ""}><option value="">No collection</option>{collections.filter((item) => item.status === "active").map((item) => <option key={item._id} value={item._id}>{item.name}</option>)}</select></Field>
      <Field label="Base price"><input name="base_price" type="number" min="0.01" step="0.01" defaultValue={product?.base_price ?? ""} required/></Field>
      <Field label="Sale price (optional)"><input name="sale_price" type="number" min="0.01" step="0.01" defaultValue={product?.sale_price ?? ""}/></Field>
      <Field label="Currency"><select name="currency" defaultValue={product?.currency || "USD"}><option>USD</option><option>KHR</option></select></Field>
      <Field label="Low stock threshold"><input name="threshold" type="number" min="0" defaultValue={product?.low_stock_threshold ?? 5}/></Field>
      <Field label="Product status"><select name="status" defaultValue={product?.status || "draft"} disabled={!canPublish}><option value="draft">Draft</option><option value="active">Active</option><option value="archived">Archived</option></select></Field>
      <Field label="Featured"><select name="featured" defaultValue={String(Boolean(product?.featured))}><option value="false">No</option><option value="true">Yes</option></select></Field>
      {!product && <Field label="Slug (optional)"><input name="slug" placeholder="generated from product name" maxLength="220"/></Field>}
      <Field label="Image URLs (one per line)"><textarea name="images" defaultValue={(product?.images || []).join("\n")} placeholder="https://…" maxLength="5000"/><small className="admin-help">This backend has no image-upload endpoint; use public image URLs.</small></Field>
      <Field label="Description (English)"><textarea name="description_en" defaultValue={product?.description_en || ""} maxLength="5000"/></Field>
      <Field label="Description (Khmer)"><textarea name="description_km" defaultValue={product?.description_km || ""} maxLength="5000"/></Field>
    </div>
    {!product && <section className="admin-variant-editor">
      <div className="admin-form-title-row"><div><h4>Product variants</h4><small>Enter a distinct SKU for each size/color combination.</small></div><button type="button" className="admin-secondary" onClick={() => setVariants((current) => [...current, { sku: "", size: "", color: "", stock: 0, price_adjustment: 0 }])}><Plus size={14}/> Add variant</button></div>
      {variants.map((variant, index) => <div className="admin-variant-row" key={index}>
        <input aria-label={`Variant ${index + 1} SKU`} placeholder="SKU" value={variant.sku} onChange={(event) => updateVariant(index, "sku", event.target.value)} required maxLength="80"/>
        <input aria-label={`Variant ${index + 1} size`} placeholder="Size" value={variant.size} onChange={(event) => updateVariant(index, "size", event.target.value)} required maxLength="40"/>
        <input aria-label={`Variant ${index + 1} color`} placeholder="Color" value={variant.color} onChange={(event) => updateVariant(index, "color", event.target.value)} required maxLength="40"/>
        <input aria-label={`Variant ${index + 1} stock`} type="number" min="0" placeholder="Stock" value={variant.stock} onChange={(event) => updateVariant(index, "stock", event.target.value)} required/>
        <input aria-label={`Variant ${index + 1} price adjustment`} type="number" step="0.01" placeholder="Price ±" value={variant.price_adjustment} onChange={(event) => updateVariant(index, "price_adjustment", event.target.value)}/>
        <button type="button" className="admin-icon danger" disabled={variants.length === 1} onClick={() => setVariants((current) => current.filter((_, rowIndex) => rowIndex !== index))} aria-label={`Remove variant ${index + 1}`}><X size={15}/></button>
      </div>)}
    </section>}
    {product && <div className="admin-state">Manage variant SKUs, size, color, and active state in the Variants section. Stock changes belong in Inventory.</div>}
    {formError && <div className="admin-notice error" role="alert">{formError}</div>}
    <div className="admin-form-actions"><button className="admin-primary" type="submit" disabled={pending}>{pending ? "Saving…" : product ? "Save product" : "Create product"}</button>{onCancel && <button className="admin-secondary" type="button" onClick={onCancel}>Cancel</button>}</div>
  </form>;
}

function PageHeader({ title, hint, actions }) {
  return <div className="admin-page-heading"><div><h2>{title}</h2>{hint && <p>{hint}</p>}</div>{actions}</div>;
}

export default function AdminDashboard({ token, onLogout }) {
  const client = useQueryClient();
  const [section, setSection] = useState("overview");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [sizeFilter, setSizeFilter] = useState("");
  const [colorFilter, setColorFilter] = useState("");
  const [productSort, setProductSort] = useState("newest");
  const [selectedProducts, setSelectedProducts] = useState([]);
  const [productTarget, setProductTarget] = useState(null);
  const [categoryTarget, setCategoryTarget] = useState(null);
  const [productFormOpen, setProductFormOpen] = useState(false);
  const [period, setPeriod] = useState("today");
  const [page, setPage] = useState(1);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [inventoryTarget, setInventoryTarget] = useState(null);
  const [inventoryHistoryOpen, setInventoryHistoryOpen] = useState(false);
  const [paymentTarget, setPaymentTarget] = useState(null);
  const [orderTarget, setOrderTarget] = useState(null);
  const [customerTarget, setCustomerTarget] = useState(null);
  const [shippingTarget, setShippingTarget] = useState(null);
  const [shippingMethodTarget, setShippingMethodTarget] = useState(null);
  const [notice, setNotice] = useState("");
  const [globalSearch, setGlobalSearch] = useState("");
  const [profileMenuOpen, setProfileMenuOpen] = useState(false);
  const productFormRef = useRef(null);

  const adminQuery = useQuery({
    queryKey: ["admin", "me"],
    enabled: Boolean(token),
    queryFn: () => api("/api/admin/me", {}, token),
    retry: false,
  });
  useEffect(() => {
    const expireSession = () => onLogout?.();
    window.addEventListener("store-session-expired", expireSession);
    return () => window.removeEventListener("store-session-expired", expireSession);
  }, [onLogout]);
  const admin = adminQuery.data;
  const visibleNavigation = navigation.filter(([, , , permission]) => allowed(admin, permission));
  const sectionAllowed = visibleNavigation.some(([key]) => key === section);
  useEffect(() => {
    if (admin && visibleNavigation.length && !sectionAllowed) setSection(visibleNavigation[0][0]);
  }, [admin, sectionAllowed, visibleNavigation]);

  const categoriesQuery = useQuery({
    queryKey: ["admin", "categories", "all"],
    enabled: Boolean(token && admin && allowed(admin, "categories.read")),
    queryFn: async () => parsePageResponse(
      await api("/api/admin/categories?limit=500", {}, token),
      "Categories",
    ),
  });
  const collectionsQuery = useQuery({
    queryKey: ["admin", "collections", "all"],
    enabled: Boolean(token && admin && allowed(admin, "products.read")),
    queryFn: () => api("/api/admin/collections?limit=200", {}, token),
  });

  const query = useQuery({
    queryKey: ["admin", section, search, filter, categoryFilter, sizeFilter, colorFilter, productSort, period, page],
    enabled: Boolean(token && admin && sectionAllowed),
    queryFn: async () => {
      const params = new URLSearchParams({ page: String(page), limit: "50" });
      if (search.trim()) params.set("search", search.trim());
      if (section === "orders") {
        const orderParams = new URLSearchParams({ page: String(page), limit: "200" });
        if (filter) orderParams.set("status", filter);
        if (search.trim()) orderParams.set("search", search.trim());
        return api(`/api/v1/admin/orders?${orderParams}`, {}, token);
      }
      if (section === "shipping") {
        const [zones, methods] = await Promise.all([
          api(`/api/admin/shipping/zones?${params}`, {}, token),
          api(`/api/admin/shipping/methods?${params}`, {}, token),
        ]);
        return { zones, methods };
      }
      if (section === "reports" || section === "overview") {
        const reportPeriod = section === "overview" ? "month" : period;
        const report = await api(`/api/admin/reports/sales?period=${reportPeriod}`, {}, token);
        if (section === "reports") return report;
        const [products, inventory, orders, customers, activities] = await Promise.all([
          allowed(admin, "products.read") ? api("/api/admin/products?limit=1", {}, token) : null,
          allowed(admin, "inventory.read") ? api("/api/admin/inventory?low_stock=true&limit=5", {}, token) : null,
          allowed(admin, "orders.read") ? api("/api/v1/admin/orders?limit=10", {}, token) : [],
          allowed(admin, "customers.read") ? api("/api/admin/customers?limit=1", {}, token) : null,
          allowed(admin, "audit_logs.read") ? api("/api/admin/audit-logs?limit=8", {}, token) : null,
        ]);
        return { report, products, inventory, orders, customers, activities };
      }
      if (section === "variants" || section === "products") {
        if (filter) params.set("status", filter);
        if (section === "products") {
          if (categoryFilter) params.set("category_id", categoryFilter);
          params.set("sort", productSort === "name" ? "name_asc" : productSort);
        }
        const pageData = await api(`/api/admin/products?${params}`, {}, token);
        return section === "products"
          ? parsePageResponse(pageData, "Products")
          : pageData;
      }
      if (section === "inventory") {
        if (filter === "low") params.set("low_stock", "true");
        if (sizeFilter.trim()) params.set("size", sizeFilter.trim());
        if (colorFilter.trim()) params.set("color", colorFilter.trim());
      }
      if (section === "payments" && filter) params.set("status", filter);
      const paths = {
        categories: "/api/admin/categories",
        collections: "/api/admin/collections",
        inventory: "/api/admin/inventory",
        payments: "/api/admin/payments",
        customers: "/api/admin/customers",
        coupons: "/api/admin/coupons",
        shipping: "/api/admin/shipping/zones",
        staff: "/api/admin/admins",
        settings: "/api/admin/settings",
      };
      return api(`${paths[section]}?${params}`, {}, token);
    },
    retry: false,
  });

  const mutation = useMutation({
    mutationFn: ({ path, method = "POST", body }) => api(path, {
      method,
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    }, token),
    onSuccess: (_, variables) => {
      setNotice(variables.successMessage || "Saved successfully.");
      setInventoryTarget(null);
      setPaymentTarget(null);
      setShippingTarget(null);
      setShippingMethodTarget(null);
      setProductTarget(null);
      setCategoryTarget(null);
      setProductFormOpen(false);
      setSelectedProducts([]);
      client.invalidateQueries({ queryKey: ["admin"] });
    },
    onError: (error) => setNotice(error.message),
  });
  const bulkArchiveMutation = useMutation({
    mutationFn: async (productIds) => Promise.allSettled(
      productIds.map((id) => api(`/api/admin/products/${id}`, { method: "DELETE" }, token)),
    ),
    onSuccess: (results, productIds) => {
      const succeeded = results.filter((result) => result.status === "fulfilled").length;
      const failed = results.length - succeeded;
      setNotice(failed
        ? `Archived ${succeeded} of ${productIds.length} products. ${failed} could not be archived.`
        : `${succeeded} product${succeeded === 1 ? "" : "s"} archived.`);
      setSelectedProducts([]);
      client.invalidateQueries({ queryKey: ["admin"] });
    },
    onError: (error) => setNotice(error.message),
  });

  const orderDetailQuery = useQuery({
    queryKey: ["admin", "order-detail", orderTarget?.id],
    enabled: Boolean(token && orderTarget?.id),
    queryFn: () => api(`/api/v1/admin/orders/${orderTarget.id}`, {}, token),
  });
  const customerOrdersQuery = useQuery({
    queryKey: ["admin", "customer-orders", customerTarget?._id],
    enabled: Boolean(token && customerTarget?._id),
    queryFn: () => api(`/api/admin/customers/${customerTarget._id}/orders?limit=50`, {}, token),
  });
  const refundRecordsQuery = useQuery({
    queryKey: ["admin", "refund-records", paymentTarget?.payment?._id],
    enabled: Boolean(token && paymentTarget?.action === "refund" && paymentTarget?.payment?._id),
    queryFn: () => api(`/api/admin/payments/${paymentTarget.payment._id}/refund-records`, {}, token),
  });
  const inventoryHistoryQuery = useQuery({
    queryKey: ["admin", "inventory-movements"],
    enabled: Boolean(token && inventoryHistoryOpen && allowed(admin, "inventory.read")),
    queryFn: () => api("/api/admin/inventory/movements?page=1&limit=50", {}, token),
  });

  const categories = categoriesQuery.data?.items || [];
  const collections = collectionsQuery.data?.items || [];
  const products = query.data?.items || [];
  const variants = useMemo(
    () => products.flatMap((product) => (product.variants || []).map((variant) => ({ ...variant, product_name: product.name_en || product.name_km }))),
    [products],
  );
  const isPending = mutation.isPending;

  function submit(event, path, body, method = "POST", successMessage) {
    event.preventDefault();
    mutation.mutate({ path, body, method, successMessage });
  }

  function switchSection(next) {
    setSection(next);
    setSearch("");
    setFilter("");
    setCategoryFilter("");
    setSizeFilter("");
    setColorFilter("");
    setSelectedProducts([]);
    setPage(1);
    setNotice("");
    setMobileOpen(false);
  }

  function searchProducts(event) {
    event.preventDefault();
    setSection("products");
    setSearch(globalSearch.trim());
    setFilter("");
    setCategoryFilter("");
    setPage(1);
    setMobileOpen(false);
  }

  function openPendingOrders() {
    setSection("orders");
    setSearch("");
    setFilter("PENDING");
    setPage(1);
    setMobileOpen(false);
  }

  function renderOverview() {
    const data = query.data || {};
    const report = data.report || {};
    const orders = Array.isArray(data.orders) ? [...data.orders].sort(
      (first, second) => new Date(second.created_at || 0) - new Date(first.created_at || 0),
    ) : [];
    const revenueSeries = (report.revenue_series || []).map((item) => ({
      ...item,
      revenue: Number(item.revenue || 0),
      label: item.date?.slice(5) || item.date,
    }));
    const statusColors = ["#9a7a3d", "#668b6f", "#71849b", "#bd7959", "#8e7e9f", "#9d9e93"];
    return <>
      <PageHeader title="Overview" hint={`All Fashion · This month · ${report.timezone || "Asia/Phnom_Penh"}`} />
      {query.isLoading ? <div className="admin-state">Loading store metrics…</div> : query.error ? <div className="admin-state admin-state-error" role="alert">{query.error.message}<button className="admin-secondary" onClick={() => query.refetch()}>Retry</button></div> : <>
        <div className="admin-stats">
          <StatCard label="Revenue this month" value={money(report.revenue)} detail={`${report.paid_orders || 0} paid orders`} />
          <StatCard label="Orders this month" value={report.total_orders ?? "—"} detail="Excludes cancelled and rejected" />
          <StatCard label="Products" value={data.products?.total ?? "—"} detail="Catalog records" />
          <StatCard label="Customers" value={data.customers?.total ?? "—"} detail="Active customer records" />
          <StatCard label="Pending payments" value={report.pending_payments ?? 0} detail="Awaiting review" />
          <StatCard label="Low-stock variants" value={data.inventory?.total ?? "—"} detail="At or below product threshold" />
        </div>
        <div className="admin-overview-grid">
          <section className="admin-panel"><h3>Revenue overview</h3><p className="admin-panel-hint">Paid orders · daily · {report.timezone || "Asia/Phnom_Penh"}</p>{revenueSeries.length ? <div className="admin-chart"><ResponsiveContainer width="100%" height="100%"><LineChart data={revenueSeries} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}><CartesianGrid stroke="#eeede8" vertical={false}/><XAxis dataKey="label" tick={{ fontSize: 10, fill: "#85877f" }} axisLine={false} tickLine={false}/><YAxis tick={{ fontSize: 10, fill: "#85877f" }} axisLine={false} tickLine={false} width={44}/><Tooltip formatter={(value) => money(value)} labelFormatter={(label) => `Date: ${label}`}/><Line type="monotone" dataKey="revenue" name="Revenue" stroke="#9a7a3d" strokeWidth={2.5} dot={false} activeDot={{ r: 4 }}/></LineChart></ResponsiveContainer></div> : <div className="admin-state">No paid sales recorded this month.</div>}</section>
          <section className="admin-panel"><h3>Orders analytics</h3><p className="admin-panel-hint">Current order status · this month</p>{report.orders_by_status?.length ? <div className="admin-chart"><ResponsiveContainer width="100%" height="100%"><BarChart data={report.orders_by_status.map((item) => ({ ...item, label: readable(item.status) }))} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}><CartesianGrid stroke="#eeede8" vertical={false}/><XAxis dataKey="label" tick={{ fontSize: 9, fill: "#85877f" }} axisLine={false} tickLine={false}/><YAxis allowDecimals={false} tick={{ fontSize: 10, fill: "#85877f" }} axisLine={false} tickLine={false} width={30}/><Tooltip/><Bar dataKey="orders" name="Orders" fill="#9a7a3d" radius={[4, 4, 0, 0]}/></BarChart></ResponsiveContainer></div> : <div className="admin-state">No orders recorded this month.</div>}</section>
        </div>
        <div className="admin-overview-grid">
          <section className="admin-panel"><h3>Best-selling products</h3>{report.best_sellers?.length ? <DataTable headers={["Product", "Units sold"]}>{report.best_sellers.map((item) => <tr key={item.name}><td>{item.name}</td><td>{item.quantity}</td></tr>)}</DataTable> : <div className="admin-state">No paid sales in this period.</div>}</section>
          <section className="admin-panel"><h3>Recent orders</h3>{orders.length ? <DataTable headers={["Order", "Customer", "Total", "Status"]}>{orders.slice(0, 6).map((order) => <tr key={order.id}><td>{order.order_number}</td><td>{order.shipping_address?.name || "—"}</td><td>{money(order.total, order.currency)}</td><td><span className={`admin-badge ${String(order.order_status).toLowerCase()}`}>{readable(order.order_status)}</span></td></tr>)}</DataTable> : <div className="admin-state">No orders yet.</div>}</section>
        </div>
        <div className="admin-overview-grid">
          <section className="admin-panel"><h3>Low-stock alerts</h3>{data.inventory?.items?.length ? <DataTable headers={["Product", "SKU", "Available", "Threshold"]}>{data.inventory.items.map((row) => <tr key={row.id}><td>{row.product_name}</td><td>{row.sku}</td><td className="admin-low-stock">{row.available_stock}</td><td>{row.low_stock_threshold}</td></tr>)}</DataTable> : <div className="admin-state">No low-stock products to report.</div>}</section>
          {allowed(admin, "audit_logs.read") && <section className="admin-panel"><h3>Recent activities</h3>{data.activities?.items?.length ? <div className="admin-activity-list">{data.activities.items.map((activity) => <article key={activity._id}><span className="admin-activity-dot"/><div><strong>{readable(activity.action)}</strong><small>{activity.target_type} · {activity.actor_id}</small></div><time>{date(activity.created_at)}</time></article>)}</div> : <div className="admin-state">No recent admin activity.</div>}</section>}
        </div>
      </>}
    </>;
  }

  function renderProducts() {
    const canCreate = allowed(admin, "products.create");
    const canArchive = allowed(admin, "products.delete");
    const categoryName = (categoryId) => categories.find((category) => category._id === categoryId)?.name_en || "Uncategorized";
    const rows = products;
    const allVisibleSelected = rows.length > 0 && rows.every((product) => selectedProducts.includes(product._id));
    return <>
      <PageHeader title="Products" hint="Live catalog records from All Fashion. Filters are applied by the store API." actions={<div className="admin-toolbar"><label className="admin-search"><Search size={16}/><input value={search} onChange={(event) => { setSearch(event.target.value); setPage(1); }} placeholder="Search products"/></label><select aria-label="Filter products by category" value={categoryFilter} onChange={(event) => { setCategoryFilter(event.target.value); setPage(1); }}><option value="">All categories</option>{categories.map((category) => <option key={category._id} value={category._id}>{category.name_en}</option>)}</select><select aria-label="Filter products by status" value={filter} onChange={(event) => { setFilter(event.target.value); setPage(1); }}><option value="">All statuses</option><option value="active">Active</option><option value="draft">Draft</option><option value="archived">Archived</option></select><select aria-label="Sort products" value={productSort} onChange={(event) => setProductSort(event.target.value)}><option value="newest">Newest</option><option value="name">Name</option><option value="price_asc">Price low-high</option><option value="price_desc">Price high-low</option></select>{rows.length > 0 && <button className="admin-secondary" onClick={() => setSelectedProducts((current) => allVisibleSelected ? current.filter((id) => !rows.some((product) => product._id === id)) : [...new Set([...current, ...rows.map((product) => product._id)])])}>{allVisibleSelected ? "Clear page" : "Select page"}</button>}{canCreate && <button className="admin-primary" onClick={() => { setProductFormOpen(true); setTimeout(() => productFormRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 0); }}><Plus size={15}/>Add product</button>}</div>} />
      {categoriesQuery.error && <div className="admin-state admin-state-error" role="alert">Could not load product categories: {categoriesQuery.error.message}<button className="admin-secondary" onClick={() => categoriesQuery.refetch()}>Retry</button></div>}
      {collectionsQuery.error && <div className="admin-state admin-state-error" role="alert">Could not load collections: {collectionsQuery.error.message}<button className="admin-secondary" onClick={() => collectionsQuery.refetch()}>Retry</button></div>}
      {productFormOpen && canCreate && <div ref={productFormRef}><ProductForm
        categories={categories}
        collections={collections}
        canPublish={allowed(admin, "products.publish")}
        pending={isPending}
        onCancel={() => setProductFormOpen(false)}
        onSave={(body) => mutation.mutate({ path: "/api/admin/products", body, successMessage: "Product created." })}
      /></div>}
      {selectedProducts.length > 0 && <div className="admin-bulk-bar"><span>{selectedProducts.length} selected</span><button className="admin-danger" disabled={!canArchive || bulkArchiveMutation.isPending} onClick={() => {
        if (window.confirm(`Archive ${selectedProducts.length} selected products?`)) bulkArchiveMutation.mutate(selectedProducts);
      }}><Archive size={14}/>Archive selected</button><button className="admin-secondary" onClick={() => setSelectedProducts([])}>Clear</button></div>}
      {query.isLoading ? <div className="admin-state">Loading products…</div> : query.error ? <div className="admin-state admin-state-error" role="alert">{query.error.message}<button className="admin-secondary" onClick={() => query.refetch()}>Retry</button></div> : rows.length === 0 ? <div className="admin-empty-panel"><Package size={28}/><h3>No products yet</h3><p>{search || categoryFilter || filter ? "No products match these filters. Try changing your search or filters." : "Your catalog is empty. Add your first product to start managing the store."}</p>{canCreate && !search && !categoryFilter && !filter && <button className="admin-primary" onClick={() => { setProductFormOpen(true); setTimeout(() => productFormRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 0); }}><Plus size={15}/>Add your first product</button>}</div> : <DataTable headers={["", "Product", "Category", "SKU", "Price", "Stock", "Status", "Created", "Actions"]}>
        {rows.map((product) => <tr key={product._id}>
          <td><input aria-label={`Select ${product.name_en}`} type="checkbox" checked={selectedProducts.includes(product._id)} onChange={(event) => setSelectedProducts((current) => event.target.checked ? [...current, product._id] : current.filter((id) => id !== product._id))}/></td>
          <td><div className="admin-product-cell">{product.images?.[0] ? <img src={product.images[0]} alt="" loading="lazy"/> : <span className="admin-product-placeholder"><Package size={17}/></span>}<div><strong>{product.name_en || "Untitled product"}</strong><small>{product.name_km || product.slug || "—"}</small></div></div></td>
          <td>{categoryName(product.category_id)}</td><td>{product.variants?.map((item) => item.sku).filter(Boolean).join(", ") || "—"}</td>
          <td>{product.sale_price != null && Number(product.sale_price) < Number(product.base_price) ? <><strong>{money(product.sale_price, product.currency)}</strong><small className="admin-price-old">{money(product.base_price, product.currency)}</small></> : money(product.base_price, product.currency)}</td>
          <td>{product.available_stock ?? product.total_stock ?? 0}</td>
          <td><span className={`admin-badge ${product.status}`}>{readable(product.status)}</span></td><td>{date(product.created_at)}</td>
          <td className="admin-actions">{allowed(admin, "products.update") && <button className="admin-secondary" onClick={() => setProductTarget(product)}>Edit</button>}
            {allowed(admin, "products.publish") && <select aria-label={`Set ${product.name_en} status`} value={product.status} disabled={isPending} onChange={(event) => mutation.mutate({ path: `/api/admin/products/${product._id}`, method: "PATCH", body: { status: event.target.value }, successMessage: "Product status updated." })}><option value="draft">Draft</option><option value="active">Active</option><option value="archived">Archived</option></select>}
            {canArchive && product.status !== "archived" && <button className="admin-icon danger" title="Archive product" onClick={() => window.confirm(`Archive ${product.name_en}?`) && mutation.mutate({ path: `/api/admin/products/${product._id}`, method: "DELETE", successMessage: "Product archived." })}><Archive size={16}/></button>}
          </td>
        </tr>)}
      </DataTable>}
      <Pagination page={page} total={query.data?.total} limit={query.data?.limit} setPage={setPage}/>
      {productTarget && <Modal title="Edit product" className="admin-modal-wide" onClose={() => setProductTarget(null)}><ProductForm
        key={productTarget._id}
        product={productTarget}
        categories={categories}
        collections={collections}
        canPublish={allowed(admin, "products.publish")}
        pending={isPending}
        onCancel={() => setProductTarget(null)}
        onSave={(body) => mutation.mutate({ path: `/api/admin/products/${productTarget._id}`, method: "PATCH", body, successMessage: "Product updated." })}
      /></Modal>}
    </>;
  }

  function renderVariants() {
    return <>
      <PageHeader title="Variants" hint="Edit SKU, size, color, and availability for product variants." />
      {query.isLoading ? <div className="admin-state">Loading variants…</div> : query.error ? <QueryError query={query}/> : <DataTable headers={["Product", "SKU", "Size", "Color", "Stock", "Active", "Edit"]}>
        {variants.map((variant) => <tr key={variant._id}><td>{variant.product_name}</td><td>{variant.sku}</td><td>{variant.size}</td><td>{variant.color}</td><td>{variant.stock}</td><td>{variant.active ? "Yes" : "No"}</td><td><form className="variant-edit" onSubmit={(event) => {
          const form = new FormData(event.currentTarget);
          submit(event, `/api/admin/variants/${variant._id}`, {
            sku: form.get("sku"), size: form.get("size"), color: form.get("color"), active: form.get("active") === "true",
          }, "PATCH", "Variant updated.");
        }}><input name="sku" defaultValue={variant.sku} aria-label="SKU"/><input name="size" defaultValue={variant.size} aria-label="Size"/><input name="color" defaultValue={variant.color} aria-label="Color"/><select name="active" defaultValue={String(Boolean(variant.active))}><option value="true">Active</option><option value="false">Inactive</option></select><button className="admin-icon" disabled={isPending} title="Save variant"><Check size={16}/></button></form></td></tr>)}
        {!variants.length && <EmptyRow colSpan={7}>No variants found. Add product sizes and colors from the Products section.</EmptyRow>}
      </DataTable>}
      <Pagination page={page} total={query.data?.total} limit={query.data?.limit} setPage={setPage}/>
    </>;
  }

  function renderCategories() {
    return <>
      <PageHeader title="Categories" hint="Categories are stored in MongoDB and remain fully dynamic." />
      {allowed(admin, "categories.create") && <AdminForm title="Add category" onSubmit={(event) => {
        const form = new FormData(event.currentTarget);
        submit(event, "/api/admin/categories", {
          name_en: form.get("name_en"), name_km: form.get("name_km"), slug: form.get("slug"),
          image: form.get("image") || null, sort_order: Number(form.get("sort_order") || 0),
          parent_id: form.get("parent_id") || null, status: form.get("status"),
        }, "POST", "Category created.");
      }}>
        <Field label="English name"><input name="name_en" required/></Field><Field label="Khmer name"><input name="name_km" required/></Field>
        <Field label="Slug"><input name="slug" required/></Field><Field label="Parent (optional)"><select name="parent_id" defaultValue=""><option value="">Top-level category</option>{categories.map((item) => <option key={item._id} value={item._id}>{item.name_en}</option>)}</select></Field>
        <Field label="Image URL"><input name="image" type="url" placeholder="https://…"/></Field><Field label="Sort order"><input name="sort_order" type="number" min="0" defaultValue="0"/></Field><Field label="Status"><select name="status"><option value="active">Active</option><option value="inactive">Inactive</option></select></Field>
      </AdminForm>}
      {query.isLoading ? <div className="admin-state">Loading categories…</div> : query.error ? <QueryError query={query}/> : <DataTable headers={["Category", "Slug", "Parent", "Status", "Actions"]}>
        {products.map((item) => <tr key={item._id}><td><div className="admin-product-cell">{item.image ? <img src={item.image} alt="" loading="lazy"/> : <span className="admin-product-placeholder"><Tags size={16}/></span>}<div><strong>{item.name_en}</strong><small>{item.name_km}</small></div></div></td><td>{item.slug}</td><td>{categories.find((parent) => parent._id === item.parent_id)?.name_en || "—"}</td><td><span className={`admin-badge ${item.status}`}>{readable(item.status)}</span></td><td className="admin-actions">{allowed(admin, "categories.update") && <button className="admin-secondary" onClick={() => setCategoryTarget(item)}>Edit</button>}{allowed(admin, "categories.delete") && <button className="admin-icon danger" title="Delete category" onClick={() => window.confirm(`Delete category ${item.name_en}?`) && mutation.mutate({ path: `/api/admin/categories/${item._id}`, method: "DELETE", successMessage: "Category deleted." })}><Archive size={16}/></button>}</td></tr>)}
        {!products.length && <EmptyRow colSpan={5}>No categories yet. Add a category above to build your catalog.</EmptyRow>}
      </DataTable>}
      <Pagination page={page} total={query.data?.total} limit={query.data?.limit} setPage={setPage}/>
      {categoryTarget && <Modal title="Edit category" onClose={() => setCategoryTarget(null)}>
        <form className="admin-form" onSubmit={(event) => {
          const form = new FormData(event.currentTarget);
          submit(event, `/api/admin/categories/${categoryTarget._id}`, {
            name_en: form.get("name_en"), name_km: form.get("name_km"), slug: form.get("slug"),
            image: form.get("image") || null, sort_order: Number(form.get("sort_order") || 0),
            parent_id: form.get("parent_id") || null, status: form.get("status"),
          }, "PATCH", "Category updated.");
        }}>
          <div className="admin-form-grid">
            <Field label="English name"><input name="name_en" defaultValue={categoryTarget.name_en} required/></Field>
            <Field label="Khmer name"><input name="name_km" defaultValue={categoryTarget.name_km} required/></Field>
            <Field label="Slug"><input name="slug" defaultValue={categoryTarget.slug} required/></Field>
            <Field label="Parent"><select name="parent_id" defaultValue={categoryTarget.parent_id || ""}><option value="">Top-level category</option>{categories.filter((item) => item._id !== categoryTarget._id).map((item) => <option key={item._id} value={item._id}>{item.name_en}</option>)}</select></Field>
            <Field label="Image URL"><input name="image" type="url" defaultValue={categoryTarget.image || ""}/></Field>
            <Field label="Sort order"><input name="sort_order" type="number" min="0" defaultValue={categoryTarget.sort_order || 0}/></Field>
            <Field label="Status"><select name="status" defaultValue={categoryTarget.status}><option value="active">Active</option><option value="inactive">Inactive</option><option value="archived">Archived</option></select></Field>
          </div>
          <button className="admin-primary" disabled={isPending}>Save category</button>
        </form>
      </Modal>}
    </>;
  }

  function renderCollections() {
    return <>
      <PageHeader title="Collections" hint="Create and organize product collections without deleting stored records." />
      {allowed(admin, "products.create") && <AdminForm title="Add collection" onSubmit={(event) => {
        const form = new FormData(event.currentTarget);
        submit(event, "/api/admin/collections", {
          name: form.get("name"), slug: form.get("slug"),
          description: form.get("description") || "", sort_order: Number(form.get("sort_order") || 0),
        }, "POST", "Collection created.");
      }}>
        <Field label="Name"><input name="name" required maxLength="100"/></Field>
        <Field label="Slug"><input name="slug" required maxLength="120"/></Field>
        <Field label="Description"><input name="description" maxLength="2000"/></Field>
        <Field label="Sort order"><input name="sort_order" type="number" min="0" defaultValue="0"/></Field>
      </AdminForm>}
      {query.isLoading ? <div className="admin-state">Loading collections…</div> : query.error ? <QueryError query={query}/> : <DataTable headers={["Name", "Slug", "Description", "Status", "Order", "Actions"]}>
        {products.map((collection) => <tr key={collection._id}>
          <td>{collection.name}</td><td>{collection.slug}</td><td>{collection.description || "—"}</td>
          <td>{readable(collection.status)}</td><td>{collection.sort_order ?? 0}</td>
          <td className="admin-actions">
            {allowed(admin, "products.update") && <select aria-label={`Set ${collection.name} status`} value={collection.status} disabled={isPending} onChange={(event) => mutation.mutate({
              path: `/api/admin/collections/${collection._id}`, method: "PATCH",
              body: { status: event.target.value }, successMessage: "Collection status updated.",
            })}><option value="active">Active</option><option value="inactive">Inactive</option></select>}
            {collection.status !== "inactive" && allowed(admin, "products.delete") && <button className="admin-danger" disabled={isPending} onClick={() => mutation.mutate({
              path: `/api/admin/collections/${collection._id}`, method: "DELETE",
              successMessage: "Collection archived.",
            })}>Archive</button>}
          </td>
        </tr>)}
        {!products.length && <EmptyRow colSpan={6}>No collections yet. Add a collection above to group products.</EmptyRow>}
      </DataTable>}
      <Pagination page={page} total={query.data?.total} limit={query.data?.limit} setPage={setPage}/>
    </>;
  }

  function renderInventory() {
    const summary = query.data?.summary || {};
    const stockValue = Object.entries(summary.stock_value_by_currency || {})
      .map(([currency, value]) => money(value, currency))
      .join(" · ") || "—";
    return <>
      <PageHeader title="Inventory" hint="Available stock excludes quantities reserved for orders. Stock value uses current retail prices." actions={<div className="admin-toolbar"><label className="admin-search"><Search size={16}/><input aria-label="Filter inventory by product or SKU" value={search} onChange={(event) => { setSearch(event.target.value); setPage(1); }} placeholder="Product or SKU"/></label><input className="admin-filter-input" aria-label="Filter inventory by size" value={sizeFilter} onChange={(event) => { setSizeFilter(event.target.value); setPage(1); }} placeholder="Size"/><input className="admin-filter-input" aria-label="Filter inventory by color" value={colorFilter} onChange={(event) => { setColorFilter(event.target.value); setPage(1); }} placeholder="Color"/><select value={filter} onChange={(event) => setFilter(event.target.value)}><option value="">All stock</option><option value="low">Low stock</option></select><button className="admin-secondary" onClick={() => setInventoryHistoryOpen(true)}>Stock history</button></div>} />
      {query.isLoading ? <div className="admin-state">Loading inventory…</div> : query.error ? <div className="admin-state admin-state-error" role="alert">{query.error.message}<button className="admin-secondary" onClick={() => query.refetch()}>Retry</button></div> : <>
        <div className="admin-stats"><StatCard label="Total stock on hand" value={summary.stock_on_hand ?? "—"} detail={`${summary.variants || 0} variants`} /><StatCard label="Low stock" value={summary.low_stock ?? "—"} detail="At or below threshold" /><StatCard label="Out of stock" value={summary.out_of_stock ?? "—"} detail="No available units" /><StatCard label="Stock value" value={stockValue} detail="Current retail value by currency"/></div>
        <DataTable headers={["Product", "Variant", "SKU", "On hand", "Reserved", "Available", "Threshold", "Action"]}>
        {products.map((row) => <tr key={row.id}><td>{row.product_name}</td><td>{row.size} · {row.color}</td><td>{row.sku}</td><td>{row.stock}</td><td>{row.reserved_stock}</td><td><span className={row.available_stock <= row.low_stock_threshold ? "admin-low-stock" : ""}>{row.available_stock}</span></td><td>{row.low_stock_threshold}</td><td><button className="admin-secondary" onClick={() => setInventoryTarget(row)} disabled={!allowed(admin, "inventory.adjust")}>Adjust</button></td></tr>)}
        {!products.length && <EmptyRow colSpan={8}>{filter === "low" ? "No low-stock variants need attention." : "No inventory variants found for these filters."}</EmptyRow>}
        </DataTable>
      </>}
      <Pagination page={page} total={query.data?.total} limit={query.data?.limit} setPage={setPage}/>
      {inventoryTarget && <Modal title={`Adjust ${inventoryTarget.product_name} · ${inventoryTarget.sku}`} onClose={() => setInventoryTarget(null)}>
        <form className="admin-form" onSubmit={(event) => {
          const form = new FormData(event.currentTarget);
          submit(event, `/api/v1/inventory/variants/${inventoryTarget.id}/adjust`, {
            quantity_change: Number(form.get("quantity_change")), reason: form.get("reason"),
          }, "POST", "Inventory adjusted and logged.");
        }}><Field label="Quantity change (+ or −)"><input name="quantity_change" type="number" required/></Field><Field label="Reason"><input name="reason" minLength="1" maxLength="300" required/></Field><button className="admin-primary" disabled={isPending}>Confirm adjustment</button></form>
      </Modal>}
      {inventoryHistoryOpen && <Modal title="Inventory movement history" onClose={() => setInventoryHistoryOpen(false)}>
        {inventoryHistoryQuery.isLoading ? <div className="admin-state">Loading stock history…</div> : inventoryHistoryQuery.error ? <QueryError query={inventoryHistoryQuery}/> : <DataTable headers={["Variant", "Change", "Reason", "Admin", "Date"]}>
          {(inventoryHistoryQuery.data?.items || []).map((movement) => <tr key={movement._id}><td>{String(movement.variant_id || "").slice(-8)}</td><td>{movement.quantity_change > 0 ? "+" : ""}{movement.quantity_change}</td><td>{movement.reason}</td><td>{movement.actor_id}</td><td>{date(movement.created_at)}</td></tr>)}
          {!inventoryHistoryQuery.data?.items?.length && <EmptyRow colSpan={5}>No inventory movements recorded.</EmptyRow>}
        </DataTable>}
      </Modal>}
    </>;
  }

  function renderOrders() {
    return <>
      <PageHeader title="Orders" hint="Status changes are validated and audited by the backend." actions={<div className="admin-toolbar"><label className="admin-search"><Search size={16}/><input aria-label="Search orders" value={search} onChange={(event) => { setSearch(event.target.value); setPage(1); }} placeholder="Order, customer, phone"/></label><select value={filter} onChange={(event) => { setFilter(event.target.value); setPage(1); }}><option value="">All statuses</option>{sections.map((status) => <option key={status} value={status}>{readable(status)}</option>)}</select></div>} />
      {query.isLoading ? <div className="admin-state">Loading orders…</div> : query.error ? <div className="admin-state admin-state-error" role="alert">{query.error.message}<button className="admin-secondary" onClick={() => query.refetch()}>Retry</button></div> : <DataTable headers={["Order", "Customer", "Date", "Items", "Total", "Payment", "Status", "Actions"]}>
        {(query.data || []).map((order) => <tr key={order.id}><td><strong>{order.order_number}</strong></td><td>{order.shipping_address?.name || "—"}<small>{order.shipping_address?.phone}</small></td><td>{date(order.created_at)}</td><td>{order.items?.reduce((total, item) => total + Number(item.quantity || 0), 0) || 0}</td><td>{money(order.total, order.currency)}</td><td>{readable(order.payment_status)}</td><td><span className={`admin-badge ${String(order.order_status).toLowerCase()}`}>{readable(order.order_status)}</span></td><td className="admin-actions"><button className="admin-secondary" onClick={() => setOrderTarget(order)}>Details</button>{(orderNext[order.order_status] || []).filter((status) => allowed(admin, `orders.${status === "REJECTED" ? "reject" : status === "CONFIRMED" ? "confirm" : status === "PROCESSING" ? "confirm" : status === "PACKED" ? "pack" : status === "SHIPPED" ? "ship" : "complete"}`)).map((status) => <button key={status} className={status === "REJECTED" ? "admin-danger" : "admin-secondary"} disabled={isPending} onClick={() => mutation.mutate({ path: `/api/v1/admin/orders/${order.id}/status`, method: "PATCH", body: { order_status: status }, successMessage: `Order ${order.order_number} marked ${readable(status)}.` })}>{readable(status)}</button>)}</td></tr>)}
        {!query.data?.length && <EmptyRow colSpan={8}>No orders match the current search or status filter.</EmptyRow>}
      </DataTable>}
      {!query.isLoading && !query.error && (page > 1 || (query.data || []).length === 200) && <div className="admin-pagination"><span>Orders page {page}{query.data?.length === 200 ? " · more results may be available" : ""}</span><div><button disabled={page <= 1} onClick={() => setPage((value) => Math.max(1, value - 1))} aria-label="Previous orders page"><ChevronLeft size={16}/></button><button disabled={(query.data || []).length < 200} onClick={() => setPage((value) => value + 1)} aria-label="Next orders page"><ChevronRight size={16}/></button></div></div>}
      {orderTarget && <Modal title={`Order ${orderTarget.order_number}`} onClose={() => setOrderTarget(null)}>
        {orderDetailQuery.isLoading ? <div className="admin-state">Loading order details…</div> : orderDetailQuery.error ? <QueryError query={orderDetailQuery}/> : (() => {
          const order = orderDetailQuery.data || orderTarget;
          return <div className="admin-detail">
            <div className="admin-form-actions"><button className="admin-secondary" onClick={() => window.print()}>Print invoice</button></div>
            <p><strong>Customer:</strong> {order.shipping_address?.name || "—"} · {order.shipping_address?.phone || "—"}</p>
            <p><strong>Address:</strong> {[order.shipping_address?.address, order.shipping_address?.district, order.shipping_address?.province].filter(Boolean).join(", ") || "—"}</p>
            <p><strong>Status:</strong> {readable(order.order_status)} · <strong>Payment:</strong> {readable(order.payment_status)}</p>
            <p><strong>Subtotal:</strong> {money(order.subtotal, order.currency)} · <strong>Discount:</strong> {money(order.discount, order.currency)} · <strong>Delivery:</strong> {money(order.delivery_fee, order.currency)}</p>
            <DataTable headers={["Product", "SKU", "Size", "Color", "Qty", "Unit price", "Line total"]}>
              {(order.items || []).map((item, index) => <tr key={`${item.variant_id}-${index}`}><td>{item.name_en || item.name_km}</td><td>{item.sku}</td><td>{item.size}</td><td>{item.color}</td><td>{item.quantity}</td><td>{money(item.unit_price, order.currency)}</td><td>{money(item.line_total, order.currency)}</td></tr>)}
              {!order.items?.length && <EmptyRow colSpan={7}/>}
            </DataTable>
            <p><strong>Total:</strong> {money(order.total, order.currency)}</p>
            <p><strong>Notes:</strong> {order.notes || "—"}</p>
          </div>;
        })()}
      </Modal>}
    </>;
  }

  function renderPayments() {
    return <>
      <PageHeader title="Payments" hint="Manual payment verification requires matching amount, currency, and reference." actions={<select value={filter} onChange={(event) => setFilter(event.target.value)}><option value="">All payments</option>{["PENDING", "PAID", "REJECTED"].map((item) => <option key={item}>{item}</option>)}</select>} />
      {query.isLoading ? <div className="admin-state">Loading payments…</div> : query.error ? <QueryError query={query}/> : <DataTable headers={["Payment", "Order", "Method", "Amount", "Recorded refunds", "Status", "Created", "Action"]}>
        {products.map((payment) => <tr key={payment._id}><td>{String(payment._id).slice(-8)}</td><td>{String(payment.order_id || "").slice(-8)}</td><td>{readable(payment.provider)}</td><td>{money(payment.amount, payment.currency)}</td><td>{money(payment.recorded_refund_amount, payment.currency)}</td><td><span className={`admin-badge ${String(payment.status).toLowerCase()}`}>{readable(payment.status)}</span></td><td>{date(payment.created_at)}</td><td className="admin-actions">{payment.status === "PENDING" && <><button className="admin-secondary" onClick={() => setPaymentTarget({ payment, action: "verify" })} disabled={!allowed(admin, "payments.verify")}>Verify</button><button className="admin-icon danger" onClick={() => setPaymentTarget({ payment, action: "reject" })} disabled={!allowed(admin, "payments.reject")} aria-label="Reject payment"><X size={16}/></button></>}{payment.status === "PAID" && allowed(admin, "payments.refund") && <button className="admin-secondary" onClick={() => setPaymentTarget({ payment, action: "refund" })}>Refund record</button>}</td></tr>)}
        {!products.length && <EmptyRow colSpan={8}>No payment records found.</EmptyRow>}
      </DataTable>}
      <Pagination page={page} total={query.data?.total} limit={query.data?.limit} setPage={setPage}/>
      {paymentTarget && <Modal title={`${paymentTarget.action === "verify" ? "Verify" : paymentTarget.action === "reject" ? "Reject" : "Record external refund"} payment`} onClose={() => setPaymentTarget(null)}>
        {paymentTarget.action === "verify" ? <form className="admin-form" onSubmit={(event) => {
          const form = new FormData(event.currentTarget);
          submit(event, `/api/admin/payments/${paymentTarget.payment._id}/verify`, {
            verified_amount: Number(form.get("verified_amount")), currency: form.get("currency"),
            provider_reference: form.get("provider_reference"), verification_note: form.get("verification_note"),
          }, "POST", "Payment marked paid after manual verification.");
        }}><Field label="Verified amount"><input name="verified_amount" type="number" min="0.01" step="0.01" defaultValue={paymentTarget.payment.amount} required/></Field><Field label="Currency"><select name="currency" defaultValue={paymentTarget.payment.currency}><option>USD</option><option>KHR</option></select></Field><Field label="Provider reference"><input name="provider_reference" minLength="3" maxLength="160" required/></Field><Field label="Verification note (min. 15 chars)"><textarea name="verification_note" minLength="15" maxLength="1000" required/></Field><button className="admin-primary" disabled={isPending}>Verify payment</button></form> : paymentTarget.action === "reject" ? <form className="admin-form" onSubmit={(event) => {
          const form = new FormData(event.currentTarget);
          submit(event, `/api/admin/payments/${paymentTarget.payment._id}/reject`, { reason: form.get("reason") }, "POST", "Payment rejected.");
        }}><Field label="Reason"><textarea name="reason" minLength="5" maxLength="500" required/></Field><button className="admin-danger" disabled={isPending}>Reject payment</button></form> : <div className="admin-detail">
          <p>Only enter an external/manual refund that has already been processed. This records the reference and amount; it does not call ABA or move funds.</p>
          <form className="admin-form" onSubmit={(event) => {
            const form = new FormData(event.currentTarget);
            submit(event, `/api/admin/payments/${paymentTarget.payment._id}/refund-records`, {
              amount: Number(form.get("amount")), currency: form.get("currency"),
              external_reference: form.get("external_reference"), note: form.get("note"),
            }, "POST", "External refund record saved.");
          }}>
            <Field label="Amount"><input name="amount" type="number" min="0.01" step="0.01" max={paymentTarget.payment.amount} required/></Field>
            <Field label="Currency"><select name="currency" defaultValue={paymentTarget.payment.currency}><option>USD</option><option>KHR</option></select></Field>
            <Field label="External refund reference"><input name="external_reference" minLength="3" maxLength="160" required/></Field>
            <Field label="Note (min. 15 chars)"><textarea name="note" minLength="15" maxLength="1000" required/></Field>
            <button className="admin-primary" disabled={isPending || !allowed(admin, "payments.refund")}>Save refund record</button>
          </form>
          <h4>Recorded refunds · {money(refundRecordsQuery.data?.recorded_refund_amount, paymentTarget.payment.currency)}</h4>
          {refundRecordsQuery.isLoading ? <div className="admin-state">Loading refund records…</div> : refundRecordsQuery.error ? <QueryError query={refundRecordsQuery}/> : <DataTable headers={["Amount", "Reference", "Note", "Recorded"]}>
            {(refundRecordsQuery.data?.items || []).map((record, index) => <tr key={`${record.external_reference}-${index}`}><td>{money(record.amount, record.currency)}</td><td>{record.external_reference}</td><td>{record.note}</td><td>{date(record.recorded_at)}</td></tr>)}
            {!refundRecordsQuery.data?.items?.length && <EmptyRow colSpan={4}>No refund records.</EmptyRow>}
          </DataTable>}
        </div>}
      </Modal>}
    </>;
  }

  function renderCustomers() {
    return <>
      <PageHeader title="Customers" hint="Customer records are read-only in this dashboard." actions={<label className="admin-search"><Search size={16}/><input value={search} onChange={(event) => { setSearch(event.target.value); setPage(1); }} placeholder="Search customers"/></label>} />
      {query.isLoading ? <div className="admin-state">Loading customers…</div> : query.error ? <div className="admin-state admin-state-error" role="alert">{query.error.message}<button className="admin-secondary" onClick={() => query.refetch()}>Retry</button></div> : <DataTable headers={["Customer", "Contact", "Orders", "Paid spend", "Joined", "History"]}>
        {products.map((customer) => <tr key={customer._id}><td><strong>{[customer.first_name, customer.last_name].filter(Boolean).join(" ") || "—"}</strong><small>Telegram ID {customer.telegram_id || "—"}</small></td><td>{customer.username ? `@${customer.username}` : ""}<small>{customer.phone || customer.email || "—"}</small></td><td>{customer.total_orders || 0}</td><td>{money(customer.total_spent)}</td><td>{date(customer.created_at)}</td><td><button className="admin-secondary" onClick={() => setCustomerTarget(customer)}>Orders</button></td></tr>)}
        {!products.length && <EmptyRow colSpan={6}>No customer records match this search.</EmptyRow>}
      </DataTable>}
      <Pagination page={page} total={query.data?.total} limit={query.data?.limit} setPage={setPage}/>
      {customerTarget && <Modal title={`Orders · ${[customerTarget.first_name, customerTarget.last_name].filter(Boolean).join(" ") || customerTarget.username || "Customer"}`} onClose={() => setCustomerTarget(null)}>
        {customerOrdersQuery.isLoading ? <div className="admin-state">Loading customer orders…</div> : customerOrdersQuery.error ? <QueryError query={customerOrdersQuery}/> : <DataTable headers={["Order", "Date", "Total", "Payment", "Status"]}>
          {(customerOrdersQuery.data?.items || []).map((order) => <tr key={order._id}><td>{order.order_number}</td><td>{date(order.created_at)}</td><td>{money(order.total, order.currency)}</td><td>{readable(order.payment_status)}</td><td>{readable(order.order_status)}</td></tr>)}
          {!customerOrdersQuery.data?.items?.length && <EmptyRow colSpan={5}>No order history found.</EmptyRow>}
        </DataTable>}
      </Modal>}
    </>;
  }

  function renderReports() {
    const report = query.data || {};
    const series = (report.revenue_series || []).map((item) => ({
      ...item,
      revenue: Number(item.revenue || 0),
      label: item.date?.slice(5) || item.date,
    }));
    return <>
      <PageHeader title="Sales reports" hint={`Revenue includes paid, non-cancelled orders · ${report.timezone || "Asia/Phnom_Penh"}`} actions={<div className="admin-toolbar"><select aria-label="Report period" value={period} onChange={(event) => setPeriod(event.target.value)}><option value="today">Today</option><option value="week">This week</option><option value="month">This month</option><option value="year">This year</option><option value="all">All time</option></select><button className="admin-secondary" onClick={() => downloadSalesCsv(report)} disabled={!query.data}>Export CSV</button></div>} />
      {query.isLoading ? <div className="admin-state">Loading report…</div> : query.error ? <div className="admin-state admin-state-error" role="alert">{query.error.message}<button className="admin-secondary" onClick={() => query.refetch()}>Retry</button></div> : <>
        <div className="admin-stats"><StatCard label="Revenue" value={money(report.revenue)} /><StatCard label="Paid orders" value={report.paid_orders || 0}/><StatCard label="Total orders" value={report.total_orders ?? 0}/><StatCard label="Pending payments" value={report.pending_payments || 0}/><StatCard label="Average order" value={money(report.average_order_value)}/></div>
        <section className="admin-panel"><h3>Revenue analytics</h3><p className="admin-panel-hint">Daily paid-order revenue · {report.timezone}</p>{series.length ? <div className="admin-chart admin-chart-large"><ResponsiveContainer width="100%" height="100%"><BarChart data={series} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}><CartesianGrid stroke="#eeede8" vertical={false}/><XAxis dataKey="label" tick={{ fontSize: 10, fill: "#85877f" }} axisLine={false} tickLine={false}/><YAxis tick={{ fontSize: 10, fill: "#85877f" }} axisLine={false} tickLine={false} width={44}/><Tooltip formatter={(value) => money(value)} labelFormatter={(label) => `Date: ${label}`}/><Bar dataKey="revenue" name="Revenue" fill="#9a7a3d" radius={[4, 4, 0, 0]}/></BarChart></ResponsiveContainer></div> : <div className="admin-state">No paid sales in the selected period.</div>}</section>
        <div className="admin-overview-grid">
          <section className="admin-panel"><h3>Order status breakdown</h3>{report.orders_by_status?.length ? <DataTable headers={["Status", "Orders"]}>{report.orders_by_status.map((item) => <tr key={item.status}><td>{readable(item.status)}</td><td>{item.orders}</td></tr>)}</DataTable> : <div className="admin-state">No orders in the selected period.</div>}</section>
          <section className="admin-panel"><h3>Best-selling products</h3><DataTable headers={["Product", "Units sold"]}>{(report.best_sellers || []).map((item) => <tr key={item.name}><td>{item.name}</td><td>{item.quantity}</td></tr>)}{!report.best_sellers?.length && <EmptyRow colSpan={2}>No paid orders in this period.</EmptyRow>}</DataTable></section>
        </div>
      </>}
    </>;
  }

  function renderCoupons() {
    return <>
      <PageHeader title="Coupons" hint="Discounts and usage limits are managed by the backend." />
      {allowed(admin, "coupons.manage") && <AdminForm title="Create coupon" onSubmit={(event) => {
        const form = new FormData(event.currentTarget);
        const limit = form.get("usage_limit");
        submit(event, "/api/admin/coupons", {
          code: form.get("code"), type: form.get("type"), value: Number(form.get("value")),
          minimum_subtotal: Number(form.get("minimum_subtotal") || 0),
          usage_limit: limit ? Number(limit) : null,
        }, "POST", "Coupon created.");
      }}>
        <Field label="Code"><input name="code" minLength="3" required/></Field><Field label="Type"><select name="type"><option value="percent">Percent</option><option value="fixed">Fixed amount</option></select></Field><Field label="Value"><input name="value" type="number" min="0.01" step="0.01" required/></Field><Field label="Minimum subtotal"><input name="minimum_subtotal" type="number" min="0" step="0.01" defaultValue="0"/></Field><Field label="Usage limit (optional)"><input name="usage_limit" type="number" min="1"/></Field>
      </AdminForm>}
      {query.isLoading ? <div className="admin-state">Loading coupons…</div> : query.error ? <QueryError query={query}/> : <DataTable headers={["Code", "Discount", "Minimum", "Usage", "Status", "Action"]}>
        {products.map((coupon) => <tr key={coupon._id}><td><strong>{coupon.code}</strong></td><td>{coupon.type === "percent" ? `${coupon.value}%` : money(coupon.value)}</td><td>{money(coupon.minimum_subtotal)}</td><td>{coupon.usage_count || 0}{coupon.usage_limit ? ` / ${coupon.usage_limit}` : ""}</td><td>{coupon.active ? "Active" : "Inactive"}</td><td>{coupon.active && allowed(admin, "coupons.manage") && <button className="admin-danger" onClick={() => mutation.mutate({ path: `/api/admin/coupons/${coupon._id}`, method: "DELETE", successMessage: "Coupon deactivated." })}>Deactivate</button>}</td></tr>)}
        {!products.length && <EmptyRow colSpan={6}>No coupons have been created yet.</EmptyRow>}
      </DataTable>}
      <Pagination page={page} total={query.data?.total} limit={query.data?.limit} setPage={setPage}/>
    </>;
  }

  function renderShipping() {
    const zones = query.data?.zones?.items || [];
    const methods = query.data?.methods?.items || [];
    return <>
      <PageHeader title="Shipping zones" hint="Delivery fees and availability are managed per province and district." />
      {allowed(admin, "shipping.manage") && <AdminForm title="Add shipping zone" onSubmit={(event) => {
        const form = new FormData(event.currentTarget);
        submit(event, "/api/admin/shipping/zones", {
          province: form.get("province"), district: form.get("district"),
          delivery_fee: Number(form.get("delivery_fee")), estimated_delivery: form.get("estimated_delivery") || "",
        }, "POST", "Shipping zone created.");
      }}>
        <Field label="Province"><input name="province" required/></Field><Field label="District"><input name="district" required/></Field><Field label="Delivery fee"><input name="delivery_fee" type="number" min="0" step="0.01" required/></Field><Field label="Estimated delivery"><input name="estimated_delivery" placeholder="1–2 days"/></Field>
      </AdminForm>}
      {allowed(admin, "shipping.manage") && <AdminForm title="Add shipping method" onSubmit={(event) => {
        const form = new FormData(event.currentTarget);
        submit(event, "/api/admin/shipping/methods", {
          code: form.get("code"), name: form.get("name"), description: form.get("description") || "",
          delivery_fee: Number(form.get("method_fee")), estimated_delivery: form.get("method_estimate") || "",
          sort_order: Number(form.get("sort_order") || 0),
        }, "POST", "Shipping method created.");
      }}>
        <Field label="Method code"><input name="code" required placeholder="standard-delivery"/></Field>
        <Field label="Name"><input name="name" required placeholder="Standard delivery"/></Field>
        <Field label="Delivery fee"><input name="method_fee" type="number" min="0" step="0.01" required/></Field>
        <Field label="Estimated delivery"><input name="method_estimate" placeholder="1–2 days"/></Field>
        <Field label="Description"><input name="description" maxLength="500"/></Field>
        <Field label="Sort order"><input name="sort_order" type="number" min="0" defaultValue="0"/></Field>
      </AdminForm>}
      {query.isLoading ? <div className="admin-state">Loading zones…</div> : query.error ? <QueryError query={query}/> : <DataTable headers={["Province", "District", "Fee", "Estimated", "Status", "Action"]}>
        {zones.map((zone) => <tr key={zone._id}><td>{zone.province}</td><td>{zone.district}</td><td>{money(zone.delivery_fee)}</td><td>{zone.estimated_delivery || "—"}</td><td>{zone.active ? "Active" : "Inactive"}</td><td className="admin-actions">{allowed(admin, "shipping.manage") && <button className="admin-secondary" onClick={() => setShippingTarget(zone)}>Edit</button>}{zone.active && allowed(admin, "shipping.manage") && <button className="admin-danger" onClick={() => mutation.mutate({ path: `/api/admin/shipping/zones/${zone._id}`, method: "DELETE", successMessage: "Shipping zone disabled." })}>Disable</button>}</td></tr>)}
        {!zones.length && <EmptyRow colSpan={6}>No shipping zones configured yet.</EmptyRow>}
      </DataTable>}
      <Pagination page={page} total={query.data?.zones?.total} limit={query.data?.zones?.limit} setPage={setPage}/>
      <section className="admin-panel"><h3>Shipping methods</h3>
        {query.isLoading ? <div className="admin-state">Loading methods…</div> : query.error ? <QueryError query={query}/> : <DataTable headers={["Name", "Code", "Fee", "Estimated", "Status", "Actions"]}>
          {methods.map((method) => <tr key={method._id}><td>{method.name}<small>{method.description}</small></td><td>{method.code}</td><td>{money(method.delivery_fee)}</td><td>{method.estimated_delivery || "—"}</td><td>{method.active ? "Active" : "Inactive"}</td><td className="admin-actions">{allowed(admin, "shipping.manage") && <button className="admin-secondary" onClick={() => setShippingMethodTarget(method)}>Edit</button>}{method.active && allowed(admin, "shipping.manage") && <button className="admin-danger" onClick={() => mutation.mutate({ path: `/api/admin/shipping/methods/${method._id}`, method: "DELETE", successMessage: "Shipping method disabled." })}>Disable</button>}</td></tr>)}
          {!methods.length && <EmptyRow colSpan={6}>No shipping methods configured.</EmptyRow>}
        </DataTable>}
      </section>
      {shippingTarget && <Modal title="Edit shipping zone" onClose={() => setShippingTarget(null)}>
        <form className="admin-form" onSubmit={(event) => {
          const form = new FormData(event.currentTarget);
          submit(event, `/api/admin/shipping/zones/${shippingTarget._id}`, {
            province: form.get("province"), district: form.get("district"),
            delivery_fee: Number(form.get("delivery_fee")),
            estimated_delivery: form.get("estimated_delivery") || "",
            active: form.get("active") === "true",
          }, "PATCH", "Shipping zone updated.");
        }}>
          <Field label="Province"><input name="province" defaultValue={shippingTarget.province} required/></Field>
          <Field label="District"><input name="district" defaultValue={shippingTarget.district} required/></Field>
          <Field label="Delivery fee"><input name="delivery_fee" type="number" min="0" step="0.01" defaultValue={shippingTarget.delivery_fee} required/></Field>
          <Field label="Estimated delivery"><input name="estimated_delivery" defaultValue={shippingTarget.estimated_delivery || ""}/></Field>
          <Field label="Status"><select name="active" defaultValue={String(Boolean(shippingTarget.active))}><option value="true">Active</option><option value="false">Inactive</option></select></Field>
          <button className="admin-primary" disabled={isPending}>Save zone</button>
        </form>
      </Modal>}
      {shippingMethodTarget && <Modal title="Edit shipping method" onClose={() => setShippingMethodTarget(null)}>
        <form className="admin-form" onSubmit={(event) => {
          const form = new FormData(event.currentTarget);
          submit(event, `/api/admin/shipping/methods/${shippingMethodTarget._id}`, {
            name: form.get("name"), description: form.get("description"),
            delivery_fee: Number(form.get("delivery_fee")),
            estimated_delivery: form.get("estimated_delivery") || "",
            sort_order: Number(form.get("sort_order")),
            active: form.get("active") === "true",
          }, "PATCH", "Shipping method updated.");
        }}>
          <Field label="Name"><input name="name" defaultValue={shippingMethodTarget.name} required/></Field>
          <Field label="Description"><input name="description" defaultValue={shippingMethodTarget.description || ""}/></Field>
          <Field label="Delivery fee"><input name="delivery_fee" type="number" min="0" step="0.01" defaultValue={shippingMethodTarget.delivery_fee} required/></Field>
          <Field label="Estimated delivery"><input name="estimated_delivery" defaultValue={shippingMethodTarget.estimated_delivery || ""}/></Field>
          <Field label="Sort order"><input name="sort_order" type="number" min="0" defaultValue={shippingMethodTarget.sort_order || 0}/></Field>
          <Field label="Status"><select name="active" defaultValue={String(Boolean(shippingMethodTarget.active))}><option value="true">Active</option><option value="false">Inactive</option></select></Field>
          <button className="admin-primary" disabled={isPending}>Save method</button>
        </form>
      </Modal>}
    </>;
  }

  function renderStaff() {
    return <>
      <PageHeader title="Staff" hint="Only an Owner can create or change admin accounts." />
      {allowed(admin, "staff.manage") && <AdminForm title="Invite admin by Telegram ID" onSubmit={(event) => {
        const form = new FormData(event.currentTarget);
        const permissions = String(form.get("permissions") || "").split(",").map((item) => item.trim()).filter(Boolean);
        submit(event, "/api/admin/admins", {
          telegram_id: Number(form.get("telegram_id")), name: form.get("name"),
          role: form.get("role"), permissions,
        }, "POST", "Admin account created.");
      }}>
        <Field label="Telegram user ID"><input name="telegram_id" type="number" min="1" required/></Field><Field label="Name"><input name="name" required/></Field><Field label="Role"><select name="role"><option value="staff">Staff</option><option value="manager">Manager</option></select></Field><Field label="Extra permissions (comma separated)"><input name="permissions" placeholder="orders.confirm, inventory.adjust"/></Field>
      </AdminForm>}
      {query.isLoading ? <div className="admin-state">Loading staff…</div> : query.error ? <QueryError query={query}/> : <DataTable headers={["Name", "Telegram ID", "Role", "Permissions", "Status", "Action"]}>
        {products.map((member) => <tr key={member._id}><td>{member.name}</td><td>{member.telegram_id}</td><td>{readable(member.role)}</td><td>{(member.permissions || []).join(", ") || "Role defaults"}</td><td>{readable(member.status)}</td><td>{allowed(admin, "staff.manage") && member.role !== "owner" && <select value={member.status} onChange={(event) => mutation.mutate({ path: `/api/admin/admins/${member._id}`, method: "PATCH", body: { status: event.target.value }, successMessage: "Staff status updated." })}><option value="active">Active</option><option value="inactive">Inactive</option></select>}</td></tr>)}
        {!products.length && <EmptyRow colSpan={6}>No staff accounts found.</EmptyRow>}
      </DataTable>}
      <Pagination page={page} total={query.data?.total} limit={query.data?.limit} setPage={setPage}/>
    </>;
  }

  function renderSettings() {
    const settings = query.data || {};
    return <>
      <PageHeader title="Store settings" hint="Changes are validated and logged by the API." />
      {query.isLoading ? <div className="admin-state">Loading settings…</div> : query.error ? <QueryError query={query}/> : <form className="admin-form admin-settings-form" onSubmit={(event) => {
        const form = new FormData(event.currentTarget);
        submit(event, "/api/admin/settings", {
          store_name: form.get("store_name"), currency: form.get("currency"), language: form.get("language"),
          notifications_enabled: form.get("notifications_enabled") === "true",
          payment_methods: form.getAll("payment_methods"),
        }, "PATCH", "Store settings saved.");
      }}>
        <h3>Store preferences</h3><div className="admin-form-grid">
          <Field label="Store name"><input name="store_name" defaultValue={settings.store_name}/></Field><Field label="Default currency"><select name="currency" defaultValue={settings.currency}><option>USD</option><option>KHR</option></select></Field><Field label="Language"><select name="language" defaultValue={settings.language}><option value="en">English</option><option value="km">Khmer</option></select></Field>
          <Field label="Notifications"><select name="notifications_enabled" defaultValue={String(settings.notifications_enabled)}><option value="true">Enabled</option><option value="false">Disabled</option></select></Field>
          <Field label="Payment methods"><div className="admin-checks">{["ABA_KHQR", "ABA_PAYWAY", "COD"].map((method) => <label key={method}><input name="payment_methods" type="checkbox" value={method} defaultChecked={settings.payment_methods?.includes(method)}/>{readable(method)}</label>)}</div></Field>
        </div><button className="admin-primary" disabled={isPending}>Save settings</button>
      </form>}
    </>;
  }

  const content = {
    overview: renderOverview,
    products: renderProducts,
    collections: renderCollections,
    variants: renderVariants,
    categories: renderCategories,
    inventory: renderInventory,
    orders: renderOrders,
    payments: renderPayments,
    customers: renderCustomers,
    reports: renderReports,
    coupons: renderCoupons,
    shipping: renderShipping,
    staff: renderStaff,
    settings: renderSettings,
  };

  if (!token) return <div className="admin-auth-screen"><div className="admin-auth-card"><Shield size={30}/><h1>All Fashion Admin</h1><p>Open this dashboard from the authenticated Telegram Mini App.</p><Link to="/">Return to store</Link></div></div>;
  if (adminQuery.isLoading) return <div className="admin-auth-screen"><div className="admin-auth-card">Checking admin access…</div></div>;
  if (adminQuery.error) return <div className="admin-auth-screen"><div className="admin-auth-card"><Shield size={30}/><h1>Admin access required</h1><p>{adminQuery.error.message}</p><Link to="/">Return to store</Link></div></div>;
  if (!visibleNavigation.length) return <div className="admin-auth-screen"><div className="admin-auth-card"><Shield size={30}/><h1>No dashboard permissions</h1><p>Your active account does not have any dashboard permissions.</p><Link to="/">Return to store</Link></div></div>;

  return <div className="admin-shell">
    {mobileOpen && <button className="admin-sidebar-scrim" onClick={() => setMobileOpen(false)} aria-label="Close navigation"/>}
    <aside className={`admin-sidebar ${mobileOpen ? "open" : ""}`}>
      <div className="admin-brand"><span className="admin-brand-mark">AF</span><div><strong>ALL FASHION</strong><small>STORE ADMIN</small></div><button className="admin-mobile-close" onClick={() => setMobileOpen(false)} aria-label="Close menu"><X size={18}/></button></div>
      <div className="admin-side-label">WORKSPACE</div>
      <nav>{visibleNavigation.map(([key, label, Icon]) => <button key={key} className={key === section ? "active" : ""} onClick={() => switchSection(key)}><Icon size={18}/><span>{label}</span>{key === section && <i/>}</button>)}</nav>
      <div className="admin-sidebar-bottom"><span className="admin-avatar">{(admin.name || "A").slice(0, 1).toUpperCase()}</span><div><strong>{admin.name || "Admin"}</strong><small>{readable(admin.role)}</small></div><Link to="/" title="Open store"><ChevronLeft size={17}/></Link></div>
    </aside>
    <main className="admin-main">
      <header className="admin-topbar">
        <button className="admin-menu-toggle" onClick={() => setMobileOpen(true)} aria-label="Open menu"><Menu size={20}/></button>
        <div className="admin-breadcrumb">All Fashion <ChevronRight size={14}/><strong>{navigation.find(([key]) => key === section)?.[1]}</strong></div>
        <form className="admin-global-search" onSubmit={searchProducts}><Search size={16}/><input aria-label="Search products" value={globalSearch} onChange={(event) => setGlobalSearch(event.target.value)} placeholder="Search products…"/></form>
        <button className="admin-top-icon" onClick={openPendingOrders} title="Open pending orders" aria-label="Open pending orders"><Bell size={17}/>{query.data?.report?.pending_payments > 0 && <i>{query.data.report.pending_payments}</i>}</button>
        <div className="admin-profile-menu">
          <button className="admin-top-user" onClick={() => setProfileMenuOpen((open) => !open)} aria-expanded={profileMenuOpen}><span>{admin.name || "Admin"}</span><b>{(admin.name || "A").slice(0, 1).toUpperCase()}</b></button>
          {profileMenuOpen && <div className="admin-profile-dropdown"><span>{readable(admin.role)}</span><Link to="/" onClick={() => setProfileMenuOpen(false)}>Open store</Link><button onClick={() => { setProfileMenuOpen(false); onLogout?.(); }}><LogOut size={14}/>Log out</button></div>}
        </div>
      </header>
      <div className="admin-content">
        {notice && <div className={`admin-notice ${mutation.isError ? "error" : ""}`} role="status">{notice}<button onClick={() => setNotice("")} aria-label="Dismiss"><X size={15}/></button></div>}
        {content[section]?.()}
      </div>
      <footer className="admin-footer">All Fashion · Cambodia <span>Admin actions are permission-checked by the API</span></footer>
    </main>
  </div>;
}

function Pagination({ page, total, limit, setPage }) {
  if (!total || total <= (limit || 50)) return null;
  const last = Math.ceil(total / (limit || 50));
  return <div className="admin-pagination"><span>Page {page} of {last} · {total} records</span><div><button disabled={page <= 1} onClick={() => setPage((value) => Math.max(1, value - 1))} aria-label="Previous page"><ChevronLeft size={16}/></button><button disabled={page >= last} onClick={() => setPage((value) => value + 1)} aria-label="Next page"><ChevronRight size={16}/></button></div></div>;
}

function Modal({ title, onClose, children, className = "" }) {
  return <div className="admin-modal-backdrop" role="presentation" onMouseDown={(event) => event.target === event.currentTarget && onClose()}><section className={`admin-modal ${className}`} role="dialog" aria-modal="true" aria-label={title}><div className="admin-modal-title"><h3>{title}</h3><button className="admin-icon" onClick={onClose} aria-label="Close"><X size={18}/></button></div>{children}</section></div>;
}
