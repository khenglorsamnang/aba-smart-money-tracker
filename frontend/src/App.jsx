import { useEffect, useMemo, useState } from "react";
import { Link, Navigate, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronRight, Heart, Home, Search, ShoppingBag, ShoppingCart, User, X } from "lucide-react";
import WebApp from "@twa-dev/sdk";
import { api } from "./api.js";
import { getLocalizedProductField } from "./productDisplay.js";
import AdminDashboard from "./AdminDashboard.jsx";

const copy = {
  en: { home:"Home", shop:"Shop", wishlist:"Wishlist", cart:"Cart", profile:"Profile", arrivals:"New arrivals", checkout:"Checkout", addToCart:"Add to cart", emptyCart:"Your cart is empty", orders:"My orders", search:"Search fashion", emptyWishlist:"Your wishlist is empty", browse:"Browse products", saved:"Saved to your wishlist", saveWishlist:"Save to wishlist", adminOnly:"Store administration is available to approved admins inside the Telegram Mini App.", openTelegram:"Open this store from Telegram to use your cart and wishlist." },
  km: { home:"ទំព័រដើម", shop:"ហាង", wishlist:"ចំណូលចិត្ត", cart:"កន្ត្រក", profile:"ប្រវត្តិ", arrivals:"ទំនិញថ្មី", checkout:"បង់ប្រាក់", addToCart:"បន្ថែមទៅកន្ត្រក", emptyCart:"កន្ត្រករបស់អ្នកទទេ", orders:"ការកម្មង់", search:"ស្វែងរកសម្លៀកបំពាក់", emptyWishlist:"មិនទាន់មានទំនិញក្នុងបញ្ជីចំណូលចិត្តទេ", browse:"មើលទំនិញ", saved:"បានរក្សាទុកក្នុងបញ្ជីចំណូលចិត្ត", saveWishlist:"រក្សាទុកក្នុងចំណូលចិត្ត", adminOnly:"ការគ្រប់គ្រងហាងប្រើបានសម្រាប់ Admin ដែលបានអនុញ្ញាតក្នុង Telegram Mini App ប៉ុណ្ណោះ។", openTelegram:"បើកហាងនេះតាម Telegram ដើម្បីប្រើកន្ត្រក និងបញ្ជីចំណូលចិត្ត។" },
};

function money(value, currency = "USD") {
  return new Intl.NumberFormat("en-US", { style:"currency", currency }).format(value || 0);
}
function HeaderBar({ title, back=false }) {
  const navigate = useNavigate();
  useEffect(() => {
    if (!back) return;
    WebApp.BackButton.show();
    WebApp.BackButton.onClick(() => navigate(-1));
    return () => WebApp.BackButton.hide();
  }, [back, navigate]);
  return <header className="topbar">{back && <button className="icon-button" onClick={() => navigate(-1)} aria-label="Back"><ArrowLeft size={20}/></button>}<h1>{title}</h1></header>;
}
function BottomNav({ t }) {
  const items = [["/",Home,t.home],["/shop",Search,t.shop],["/wishlist",Heart,t.wishlist],["/cart",ShoppingCart,t.cart],["/profile",User,t.profile]];
  return <nav className="bottom-nav">{items.map(([path,Icon,label]) => <Link key={path} to={path}><Icon size={20}/><span>{label}</span></Link>)}</nav>;
}
function ProductCard({ product, language }) {
  const name = getLocalizedProductField(product, "name", language);
  return <Link className="product-card" to={`/product/${product._id}`}><div className="product-image">{product.images?.[0] ? <img src={product.images[0]} alt={name}/> : <ShoppingBag/>}</div><h3>{name || "Untitled product"}</h3><p>{money(product.sale_price || product.base_price, product.currency)}</p></Link>;
}
function HomePage({ t, language }) {
  const { data, isLoading, error } = useQuery({ queryKey:["products","featured"], queryFn:()=>api("/api/v1/products?sort=featured&limit=12") });
  const products = data?.items || [];
  return <main><HeaderBar title="Fashion Store"/><section className="hero"><span>NEW SEASON</span><h2>{language === "km" ? "រចនាប័ទ្មទំនើប" : "Modern luxury"}</h2><Link className="gold-button" to="/shop">{t.shop}<ChevronRight size={17}/></Link></section><section><div className="section-title"><h2>{t.arrivals}</h2><Link to="/shop">View all</Link></div>{isLoading && <div className="state-card">Loading products…</div>}{error && <div className="state-card error" role="alert">{error.message}</div>}{!isLoading && !error && products.length === 0 && <div className="store-empty"><ShoppingBag size={24}/><strong>No products available yet</strong><span>Check back soon for new arrivals.</span></div>}<div className="product-grid">{products.map(product => <ProductCard key={product._id} product={product} language={language}/>)}</div></section></main>;
}
function ShopPage({ t, language }) {
  const [search,setSearch]=useState("");
  const {data,isLoading,error}=useQuery({queryKey:["products",search],queryFn:()=>api(`/api/v1/products?limit=40${search ? `&search=${encodeURIComponent(search)}` : ""}`)});
  const products = data?.items || [];
  return <main><HeaderBar title={t.shop}/><div className="search-box"><Search size={18}/><input value={search} onChange={e=>setSearch(e.target.value)} placeholder={t.search}/></div>{isLoading && <div className="state-card">Loading products…</div>}{error && <div className="state-card error" role="alert">{error.message}</div>}{!isLoading && !error && products.length === 0 && <div className="store-empty"><ShoppingBag size={24}/><strong>{search ? "No matching products" : "No products available yet"}</strong>{search ? <button className="text-button" onClick={()=>setSearch("")}>Clear search</button> : <span>New styles will appear here when available.</span>}</div>}<div className="product-grid">{products.map(product=><ProductCard key={product._id} product={product} language={language}/>)}</div></main>;
}
function ProductPage({language,token,t}) {
  const {id}=useParams(); const navigate=useNavigate(); const queryClient=useQueryClient();
  const [variantId,setVariantId]=useState(""); const [quantity,setQuantity]=useState(1);
  const {data:product,isLoading,error}=useQuery({queryKey:["product",id],queryFn:()=>api(`/api/v1/products/${id}`)});
  const addCart=useMutation({mutationFn:()=>api("/api/v1/cart/items",{method:"PUT",body:JSON.stringify({product_id:id,variant_id:variantId,quantity})},token),onSuccess:()=>{queryClient.invalidateQueries({queryKey:["cart"]});navigate("/cart");}});
  const saveWishlist=useMutation({mutationFn:()=>api("/api/v1/wishlist",{method:"POST",body:JSON.stringify({product_id:id})},token),onSuccess:()=>queryClient.invalidateQueries({queryKey:["wishlist"]})});
  if(isLoading)return <main><HeaderBar title="" back/><div className="state-card">Loading...</div></main>;
  if(error)return <main><HeaderBar title="" back/><div className="state-card error">{error.message}</div></main>;
  const name = getLocalizedProductField(product, "name", language) || "Untitled product";
  const description = getLocalizedProductField(product, "description", language);
  return <main><HeaderBar title={name} back/><div className="detail-image">{product.images?.[0]?<img src={product.images[0]} alt={name}/>:<ShoppingBag/>}</div><section className="detail"><h2>{name}</h2><p className="price">{money(product.sale_price||product.base_price,product.currency)}</p>{description&&<p className="description">{description}</p>}<label>Size / Color</label><div className="variant-list">{product.variants?.map(v=><button key={v._id} className={variantId===v._id?"selected":""} onClick={()=>setVariantId(v._id)}>{v.size} · {v.color}</button>)}</div>{product.variants?.length===0&&<div className="store-empty">No variants are currently available.</div>}<div className="quantity"><button onClick={()=>setQuantity(v=>Math.max(1,v-1))} aria-label="Decrease quantity">−</button><span>{quantity}</span><button onClick={()=>setQuantity(v=>v+1)} aria-label="Increase quantity">+</button></div>{addCart.error&&<div className="state-card error" role="alert">{addCart.error.message}</div>}{saveWishlist.error&&<div className="state-card error" role="alert">{saveWishlist.error.message}</div>}{saveWishlist.isSuccess&&<div className="state-card success" role="status">{t.saved}</div>}<button className="gold-button full" disabled={!variantId||!token||addCart.isPending} onClick={()=>addCart.mutate()}>{addCart.isPending?"Adding…":t.addToCart}</button><button className="wishlist-button" disabled={!token||saveWishlist.isPending} onClick={()=>saveWishlist.mutate()}><Heart size={17}/>{saveWishlist.isPending?"Saving…":t.saveWishlist}</button>{!token&&<small className="hint">{t.openTelegram}</small>}</section></main>;
}
function CartPage({t,token}) {
  const navigate=useNavigate(); const queryClient=useQueryClient();
  const {data,isLoading,error}=useQuery({queryKey:["cart"],enabled:Boolean(token),queryFn:()=>api("/api/v1/cart",{},token)});
  const remove=useMutation({mutationFn:variantId=>api(`/api/v1/cart/items/${variantId}`,{method:"DELETE"},token),onSuccess:()=>queryClient.invalidateQueries({queryKey:["cart"]})});
  if(!token)return <main><HeaderBar title={t.cart}/><div className="store-empty"><ShoppingCart size={24}/><strong>{t.openTelegram}</strong></div></main>;
  return <main><HeaderBar title={t.cart}/>{isLoading&&<div className="state-card">Loading cart…</div>}{error&&<div className="state-card error" role="alert">{error.message}</div>}{!isLoading&&!error&&!data?.items?.length&&<div className="store-empty"><ShoppingCart size={24}/><strong>{t.emptyCart}</strong><Link className="gold-button" to="/shop">{t.browse}</Link></div>}<div className="cart-list">{data?.items?.map(item=><article className="cart-row" key={item.variant_id}><div><strong>Item {String(item.variant_id).slice(-8)}</strong><span>Quantity {item.quantity}</span></div><button className="text-button" disabled={remove.isPending} onClick={()=>remove.mutate(item.variant_id)}>Remove</button></article>)}</div>{data?.items?.length>0&&<button className="gold-button full" onClick={()=>navigate("/checkout")}>{t.checkout}</button>}{remove.error&&<div className="state-card error" role="alert">{remove.error.message}</div>}</main>;
}
function CheckoutPage({token,t}) {
  const [form,setForm]=useState({name:"",phone:"",address:"",province:"",district:"",instructions:"",payment_method:"COD"}); const [coupon,setCoupon]=useState("");
  const navigate=useNavigate();
  const checkout=useMutation({mutationFn:()=>api("/api/v1/checkout",{method:"POST",headers:{"Idempotency-Key":crypto.randomUUID()},body:JSON.stringify({shipping_address:{name:form.name,phone:form.phone,address:form.address,province:form.province,district:form.district,instructions:form.instructions},payment_method:form.payment_method,coupon_code:coupon||null})},token),onSuccess:()=>navigate("/orders")});
  if(!token)return <main><HeaderBar title={t.checkout} back/><div className="state-card">Open this Mini App from Telegram.</div></main>;
  return <main><HeaderBar title={t.checkout} back/><form className="form-card" onSubmit={e=>{e.preventDefault();checkout.mutate();}}>{["name","phone","address","province","district","instructions"].map(field=><label key={field}>{field==="address"?"Delivery address":field[0].toUpperCase()+field.slice(1)}<input required={field!=="instructions"} value={form[field]} onChange={e=>setForm({...form,[field]:e.target.value})}/></label>)}<label>Coupon<input value={coupon} onChange={e=>setCoupon(e.target.value)}/></label><label>Payment method<select value={form.payment_method} onChange={e=>setForm({...form,payment_method:e.target.value})}><option value="COD">Cash on Delivery</option><option value="ABA_KHQR">ABA KHQR</option><option value="ABA_PAYWAY">ABA PayWay</option></select></label>{checkout.error&&<div className="state-card error">{checkout.error.message}</div>}<button className="gold-button full" type="submit" disabled={checkout.isPending}>{checkout.isPending?"Confirming...":"Confirm order"}</button></form></main>;
}
function OrdersPage({t,token}) {
  const {data,isLoading,error}=useQuery({queryKey:["orders"],enabled:Boolean(token),queryFn:()=>api("/api/v1/orders",{},token)});
  return <main><HeaderBar title={t.orders}/>{!token?<div className="store-empty"><ShoppingBag size={24}/><strong>{t.openTelegram}</strong></div>:isLoading?<div className="state-card">Loading orders…</div>:error?<div className="state-card error" role="alert">{error.message}</div>:!data?.length?<div className="store-empty"><ShoppingBag size={24}/><strong>No orders yet</strong><Link className="gold-button" to="/shop">{t.browse}</Link></div>:<div className="cart-list">{data.map(order=><article className="cart-row" key={order.id}><div><strong>{order.order_number}</strong><span>{order.order_status} · {order.payment_status}</span></div><strong>{money(order.total,order.currency)}</strong></article>)}</div>}</main>;
}
function WishlistPage({t,token,language}) {
  const {data,isLoading,error}=useQuery({queryKey:["wishlist"],enabled:Boolean(token),queryFn:()=>api("/api/v1/wishlist",{},token)});
  const queryClient=useQueryClient();
  const remove=useMutation({mutationFn:(productId)=>api(`/api/v1/wishlist/${productId}`,{method:"DELETE"},token),onSuccess:()=>queryClient.invalidateQueries({queryKey:["wishlist"]})});
  return <main><HeaderBar title={t.wishlist}/>{!token?<div className="store-empty"><Heart size={24}/><strong>{t.openTelegram}</strong></div>:isLoading?<div className="state-card">Loading wishlist…</div>:error?<div className="state-card error" role="alert">{error.message}</div>:!data?.length?<div className="store-empty"><Heart size={24}/><strong>{t.emptyWishlist}</strong><Link className="gold-button" to="/shop">{t.browse}</Link></div>:<div className="product-grid wishlist-grid">{data.map(product=><article className="wishlist-item" key={product._id}><ProductCard product={product} language={language}/><button className="wishlist-remove" onClick={()=>remove.mutate(product._id)} disabled={remove.isPending} aria-label={`Remove ${getLocalizedProductField(product,"name",language)} from wishlist`}><X size={15}/></button></article>)}</div>}{remove.error&&<div className="state-card error" role="alert">{remove.error.message}</div>}</main>;
}
function ProfilePage({t,language,setLanguage,token}) {
  const {data:admin,isLoading,error}=useQuery({queryKey:["store-admin","me"],enabled:Boolean(token),queryFn:()=>api("/api/admin/me",{},token),retry:false});
  return <main><HeaderBar title={t.profile}/><section className="form-card"><label>Language</label><div className="variant-list"><button className={language==="en"?"selected":""} onClick={()=>setLanguage("en")}>English</button><button className={language==="km"?"selected":""} onClick={()=>setLanguage("km")}>ភាសាខ្មែរ</button></div>{admin?<Link className="admin-entry-link" to="/admin">Open store admin dashboard</Link>:!token?<p className="profile-note">{t.adminOnly}</p>:isLoading?<p className="profile-note">Checking admin access…</p>:error&&<p className="profile-note">{t.adminOnly}</p>}</section></main>;
}
export default function App() {
  const [language,setLanguage]=useState(()=>localStorage.getItem("store-language")||(WebApp.initDataUnsafe?.user?.language_code==="km"?"km":"en"));
  const [token,setToken]=useState(""); const [authError,setAuthError]=useState(""); const t=copy[language];
  useEffect(()=>{localStorage.setItem("store-language",language)},[language]);
  useEffect(()=>{
    WebApp.ready(); WebApp.expand();
    document.documentElement.style.setProperty("--tg-bg",WebApp.themeParams?.background_color||"#0B0B0D");
    if(!WebApp.initData)return;
    api("/api/v1/auth/telegram",{method:"POST",body:JSON.stringify({init_data:WebApp.initData})}).then(data=>setToken(data.access_token)).catch(reason=>setAuthError(reason.message));
  },[]);
  const body=useMemo(()=> <Routes><Route path="/admin/*" element={<AdminDashboard token={token} onLogout={() => setToken("")}/>}/><Route path="/" element={<><HomePage t={t} language={language}/><BottomNav t={t}/></>}/><Route path="/shop" element={<><ShopPage t={t} language={language}/><BottomNav t={t}/></>}/><Route path="/product/:id" element={<><ProductPage language={language} token={token} t={t}/><BottomNav t={t}/></>}/><Route path="/cart" element={<><CartPage t={t} token={token}/><BottomNav t={t}/></>}/><Route path="/checkout" element={<><CheckoutPage t={t} token={token}/><BottomNav t={t}/></>}/><Route path="/orders" element={<><OrdersPage t={t} token={token}/><BottomNav t={t}/></>}/><Route path="/wishlist" element={<><WishlistPage t={t} token={token} language={language}/><BottomNav t={t}/></>}/><Route path="/profile" element={<><ProfilePage t={t} language={language} setLanguage={setLanguage} token={token}/><BottomNav t={t}/></>}/><Route path="*" element={<Navigate to="/" replace/>}/></Routes>,[t,language,token]);
  return <>{authError&&<div className="auth-alert">{authError}</div>}{body}</>;
}
