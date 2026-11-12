import { useEffect, useState } from 'react';
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { Activity, ArrowDownRight, ArrowUpRight, BarChart3, Clock3, ExternalLink, Info, Newspaper, RefreshCw, ShieldAlert, Target, Waves } from 'lucide-react';

const API = import.meta.env.VITE_API_URL || '';
const money = (v, digits = 2) => v == null ? '—' : new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: digits }).format(v);
const compact = v => v == null ? '—' : new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 }).format(v);
const pct = v => v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}%`;
const shortTime = value => value ? new Date(value).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '—';
const localStamp = value => value ? new Date(value).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZoneName: 'short' }) : '—';

function Stat({ label, value, sub, icon: Icon, tone = '' }) {
  return <article className="stat"><div className="stat-top"><span>{label}</span><Icon size={16}/></div><strong className={tone}>{value}</strong><small>{sub}</small></article>;
}
function SectionTitle({ eyebrow, title, right }) { return <div className="section-title"><div><span className="eyebrow">{eyebrow}</span><h2>{title}</h2></div>{right}</div>; }

export default function App() {
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const [interval, setTimeframe] = useState('1h');
  const [riskBudget, setRiskBudget] = useState('');
  const [updated, setUpdated] = useState(null);
  const [backtestData, setBacktestData] = useState(null);
  const [backtestLoading, setBacktestLoading] = useState(true);
  const [backtestError, setBacktestError] = useState('');
  const [paper, setPaper] = useState(null);
  const [paperSettings, setPaperSettings] = useState({ interval: '1h', starting_balance_usdt: 10000, risk_per_trade_usdt: 10, daily_loss_limit_usdt: 50, max_exposure_pct: 50 });
  const [paperSettingsLoaded, setPaperSettingsLoaded] = useState(false);
  const [paperBusy, setPaperBusy] = useState(false);
  const [paperError, setPaperError] = useState('');

  async function load() {
    setBusy(true); setError('');
    try {
      const response = await fetch(`${API}/api/analysis?interval=${interval}&candles_count=200`);
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail || 'Data provider did not return a complete analysis.');
      setData(body); setUpdated(new Date());
    } catch (err) {
      setData(null);
      setError(err.message);
    }
    finally { setBusy(false); }
  }
  useEffect(() => { load(); }, [interval]);
  useEffect(() => { const timer = setInterval(load, 60000); return () => clearInterval(timer); }, [interval]);
  useEffect(() => {
    let cancelled = false;
    setBacktestLoading(true); setBacktestError('');
    fetch(`${API}/api/backtest?interval=${interval}`)
      .then(async response => { const body = await response.json(); if (!response.ok) throw new Error(body.detail || 'Backtest data unavailable'); return body; })
      .then(body => { if (!cancelled) setBacktestData(body); })
      .catch(err => { if (!cancelled) { setBacktestData(null); setBacktestError(err.message); } })
      .finally(() => { if (!cancelled) setBacktestLoading(false); });
    return () => { cancelled = true; };
  }, [interval]);
  useEffect(() => {
    let active = true;
    const refreshPaper = async () => {
      try {
        const response = await fetch(`${API}/api/paper/status`);
        const body = await response.json();
        if (!response.ok) throw new Error(body.detail || 'Paper status unavailable');
        if (!active) return;
        setPaper(body);
        if (!paperSettingsLoaded) { setPaperSettings(body.settings); setPaperSettingsLoaded(true); }
      } catch (err) { if (active) setPaperError(err.message); }
    };
    refreshPaper();
    const timer = setInterval(refreshPaper, 5000);
    return () => { active = false; clearInterval(timer); };
  }, [paperSettingsLoaded]);

  async function paperRequest(path, method = 'POST', body = undefined) {
    setPaperBusy(true); setPaperError('');
    try {
      const response = await fetch(`${API}${path}`, { method, headers: body ? { 'Content-Type': 'application/json' } : undefined, body: body ? JSON.stringify(body) : undefined });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Paper trading request failed');
      setPaper(result);
      if (path.endsWith('/settings')) { setPaperSettings(result.settings); setPaperSettingsLoaded(true); }
    } catch (err) { setPaperError(err.message); }
    finally { setPaperBusy(false); }
  }

  const positive = data?.signal === 'LONG';
  const negative = data?.signal === 'SHORT';
  const action = data?.action || (positive ? 'BUY / LONG' : negative ? 'SELL / SHORT' : data ? 'WAIT · NO TRADE' : busy ? 'LOADING' : 'UNAVAILABLE');
  const tradePlan = data?.trade_plan;
  const signalIssued = data?.analysis_generated_at_utc;
  const signalStart = signalIssued ? localStamp(signalIssued) : '—';
  const signalEnd = tradePlan?.valid_until_utc ? localStamp(tradePlan.valid_until_utc) : '—';
  const fundingError = data?.provenance?.derivatives?.error;
  const crossCheck = data?.data_quality?.price_cross_check;
  const budget = Number(riskBudget);
  const estimatedBtc = tradePlan?.status === 'indicative_plan' && budget > 0 && tradePlan.risk_per_btc_usdt > 0 ? budget / tradePlan.risk_per_btc_usdt : null;
  const change24 = data?.fundamental_context?.change_24h_pct;
  const chart = (data?.indicators?.chart || []).map(point => ({ ...point, label: new Date(point.time).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit' }) }));

  return <main className="shell">
    <header className="topbar">
      <a className="brand" href="#top"><span className="brand-mark"><Activity size={19}/></span><span>Signal<span className="brand-soft">Lab</span><small>BTC / USDT RESEARCH</small></span></a>
      <div className="market-pill"><span className={data ? 'live-dot' : 'preview-dot'}/>{data ? 'BINANCE ANALYSIS READY' : error ? 'SOURCE DATA UNAVAILABLE' : 'CONNECTING TO SOURCES'} <span className="pill-divider"/> BINANCE · COINGECKO · RSS</div>
      <div className="top-actions"><span className="refresh-label">{updated ? `Updated ${shortTime(updated)}` : 'Connecting'}</span><button className="icon-button" onClick={load} aria-label="Refresh data" disabled={busy}><RefreshCw size={16} className={busy ? 'spin' : ''}/></button></div>
    </header>

    <section className="hero" id="top">
      <div><div className="breadcrumb">MARKET OVERVIEW <span>/</span> BITCOIN</div><h1>Bitcoin <span>market intelligence</span></h1><p className="hero-copy">A structured read of price action, market context, and catalyst flow.</p></div>
      <div className="hero-controls"><label htmlFor="timeframe">ANALYSIS WINDOW</label><select id="timeframe" value={interval} onChange={e => setTimeframe(e.target.value)}>{['15m','1h','4h','1d'].map(x => <option key={x}>{x}</option>)}</select></div>
    </section>

    {error && <div className="error-banner"><ShieldAlert size={18}/><div><strong>Analysis feed unavailable</strong><span>{error} Check that the Python API is running and providers are reachable.</span></div><button onClick={load}>Retry</button></div>}

    <section className="overview-grid">
      <article className={`signal-card ${positive ? 'long' : negative ? 'short' : ''}`}>
        <div className="signal-card-head"><span className="eyebrow">RULE-BASED RESEARCH SIGNAL <span className={data ? 'live-dot' : 'preview-dot'}/></span><span className="confidence">{data?.evidence_strength || '—'} evidence</span></div>
        <div className="signal-main"><div><span className="signal-label">BTC / USDT · {interval.toUpperCase()}</span><div className="signal-word">{action}</div></div><div className="signal-symbol">{positive ? <ArrowUpRight size={38}/> : negative ? <ArrowDownRight size={38}/> : <Activity size={34}/>}</div></div>
        <div className="score-line"><span>Directional evidence</span><span>Long {data?.score?.long ?? '—'} <i>/</i> Short {data?.score?.short ?? '—'}</span></div>
        <div className="score-track"><span style={{ width: `${data ? Math.min(100, data.score.long / Math.max(1, data.score.long + data.score.short) * 100) : 50}%` }}/></div>
        <p className="signal-foot">{data ? `Based on the last fully closed ${interval} candle at ${data.candle_as_of_utc ? new Date(data.candle_as_of_utc).toLocaleString() : 'timestamp unavailable'}.` : 'No buy/sell signal is issued until source data is available.'} Research output only; no order is placed.</p>
      </article>
      <div className="stats-grid">
        <Stat label="LIVE SPOT PRICE" value={money(data?.price)} sub={`Binance ticker · signal timeframe ${data?.interval || interval}`} icon={BarChart3}/>
        <Stat label="24H CHANGE" value={pct(change24)} sub="CoinGecko aggregated market" icon={change24 >= 0 ? ArrowUpRight : ArrowDownRight} tone={change24 > 0 ? 'green-text' : change24 < 0 ? 'red-text' : ''}/>
        <Stat label="FUNDING RATE" value={data?.indicators?.funding_rate == null ? 'Unavailable' : `${(data.indicators.funding_rate * 100).toFixed(4)}%`} sub={fundingError ? `Binance endpoint unreachable: ${fundingError.slice(0, 85)}` : 'Binance perpetual · last settled rate'} icon={Waves}/>
        <Stat label="RSI · 14" value={data?.indicators?.rsi_14?.toFixed(1) ?? '—'} sub="Momentum · neutral zone 45–55" icon={Activity}/>
      </div>
    </section>

    <section className="trade-plan panel">
      <SectionTitle eyebrow="PRICE PLAN · INDICATIVE" title="Entry, invalidation & target" right={<span className={`source-tag ${tradePlan?.status === 'indicative_plan' ? 'plan-ready' : ''}`}>{tradePlan?.status === 'indicative_plan' ? action : 'NO TRADE PLAN'}</span>}/>
      {tradePlan?.status === 'indicative_plan' ? <>
        <p className="section-note"><strong>{positive ? 'BUY BTC' : 'SELL / SHORT BTC'} signal issued at {signalStart}. It is valid until {signalEnd} (your local time).</strong> Consider an entry only if BTC reaches the entry range before it expires. If it does not reach the range in time, skip this setup. The direction comes from the last fully closed {interval} candle.</p>
        <div className="plan-levels">
          <div className="entry-level"><span>ENTRY ZONE · USDT</span><b>{money(tradePlan.entry_zone.low)} – {money(tradePlan.entry_zone.high)}</b><small>Limit fill is not guaranteed</small></div>
          <div><span>STOP / INVALIDATION</span><b>{money(tradePlan.stop_loss)}</b><small>Estimated risk: {money(tradePlan.risk_per_btc_usdt)} per BTC</small></div>
          <div className="target-level"><span>TAKE PROFIT · 1.5R</span><b>{money(tradePlan.take_profit)}</b><small>Indicative target</small></div>
          <div><span>VALID THROUGH</span><b>{new Date(tradePlan.valid_until_utc).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', timeZoneName: 'short' })}</b><small>{localStamp(tradePlan.valid_until_utc)} · then expire</small></div>
        </div>
        <div className="size-row"><label><span>OPTIONAL RISK BUDGET</span><div><span>$</span><input type="number" min="0" step="1" inputMode="decimal" placeholder="Enter max loss" value={riskBudget} onChange={e => setRiskBudget(e.target.value)}/></div></label><div className="size-result"><span>ESTIMATED BTC SIZE</span><b>{estimatedBtc ? `${estimatedBtc.toFixed(6)} BTC` : 'Enter a risk budget'}</b>{estimatedBtc && <small>≈ {money(estimatedBtc * data.price, 0)} notional · before fees/slippage</small>}</div></div>
        <div className="plan-note"><Info size={14}/><span>{tradePlan.method} Size estimate uses risk budget ÷ distance from entry midpoint to stop. Leverage, fees, funding, spread, slippage, and liquidation risk are excluded. Nothing is sent to Binance.</span></div>
      </> : <div className="plan-wait"><Target size={20}/><span>{tradePlan?.reason || 'A trade plan appears only when the signal and live price checks pass. No order is placed.'}</span></div>}
    </section>

    <section className="content-grid">
      <article className="panel chart-panel">
        <SectionTitle eyebrow="TECHNICAL PICTURE" title="Price structure" right={<div className="legend"><span/> BTC / USDT · {interval}</div>}/>
        <div className="price-row"><strong>{money(data?.price)}</strong><span className={change24 > 0 ? 'green-text' : change24 < 0 ? 'red-text' : ''}>{pct(change24)} <small>24h</small></span></div>
        <div className="chart-wrap">{chart.length ? <ResponsiveContainer width="100%" height="100%"><AreaChart data={chart} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}><defs><linearGradient id="priceFill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#32c69a" stopOpacity={0.24}/><stop offset="95%" stopColor="#32c69a" stopOpacity={0}/></linearGradient></defs><CartesianGrid stroke="#202a34" vertical={false}/><XAxis dataKey="label" tick={{ fill:'#73818d', fontSize:10 }} axisLine={false} tickLine={false} minTickGap={38}/><YAxis orientation="right" domain={['auto','auto']} tickFormatter={v => `$${(v / 1000).toFixed(0)}k`} tick={{ fill:'#73818d', fontSize:10 }} axisLine={false} tickLine={false} width={44}/><Tooltip contentStyle={{ background:'#131c25', border:'1px solid #2b3742', borderRadius:8, color:'#edf3f5' }} formatter={value => [money(value), 'Close']}/><Area type="monotone" dataKey="close" stroke="#42d1a4" strokeWidth={2} fill="url(#priceFill)" dot={false} activeDot={{ r:4 }}/></AreaChart></ResponsiveContainer> : <div className="chart-empty">{busy ? 'Loading market structure…' : 'Chart data unavailable'}</div>}</div>
        <div className="indicator-strip"><span>EMA 12 <b>{money(data?.indicators?.ema_12)}</b></span><span>EMA 26 <b>{money(data?.indicators?.ema_26)}</b></span><span>ATR 14 <b>{money(data?.indicators?.atr_14)}</b></span><span>RVOL <b>{data?.indicators?.volume_vs_20_bar_average ?? '—'}×</b></span></div>
      </article>

      <article className="panel evidence-panel">
        <SectionTitle eyebrow="SIGNAL RATIONALE" title="Evidence ledger" right={<span className="count-tag">{data?.reasons?.length ?? 0} inputs</span>}/>
        <div className="evidence-list">{data?.reasons?.map((reason, i) => <div className="evidence-item" key={i}><span className={`evidence-marker ${reason.toLowerCase().includes('bearish') || reason.toLowerCase().includes('below') || reason.toLowerCase().includes('buy-side') ? 'bear' : reason.toLowerCase().includes('neutral') ? 'neutral' : 'bull'}`}/><span>{reason}</span></div>) || <div className="chart-empty">Analysis reasons appear when data loads.</div>}</div>
        <div className="band-box"><span className="band-label">BOLLINGER BAND · 20, 2σ</span><div className="band-values"><span>LOWER <b>{money(data?.indicators?.bollinger_20?.lower)}</b></span><span>MID <b>{money(data?.indicators?.bollinger_20?.middle)}</b></span><span>UPPER <b>{money(data?.indicators?.bollinger_20?.upper)}</b></span></div><div className="band-track"><span style={{ left: `${Math.max(0, Math.min(100, (data?.indicators?.bollinger_20?.close_position_0_to_1 ?? .5) * 100))}%` }}/></div></div>
        <div className="source-ledger"><span className="band-label">INPUT PROVENANCE & QUALITY</span><div><span>PRICE & INDICATORS</span><b>Binance Spot REST · {data?.provenance?.technical?.candle_state === 'closed' ? 'closed candle' : 'unavailable'}</b></div><div><span>LIVE ENTRY REFERENCE</span><b>{data?.provenance?.live_ticker?.provider || 'Binance Spot'} · {data?.provenance?.live_ticker?.status || 'unavailable'}</b></div><div><span>PRICE CROSS-CHECK</span><b>CoinGecko · {crossCheck?.status || 'unavailable'}{crossCheck?.difference_pct != null ? ` · Δ ${crossCheck.difference_pct}%` : ''}</b></div><div><span>PERPETUAL FUNDING</span><b>Binance USDⓈ-M · {data?.provenance?.derivatives?.status || 'unavailable'}</b></div><div><span>MARKET / SUPPLY CONTEXT</span><b>CoinGecko · {data?.provenance?.fundamentals?.status || 'unavailable'}</b></div><div><span>HEADLINES</span><b>Publisher RSS · source links shown; human verification required</b></div></div>
      </article>
    </section>

    <section className="content-grid lower-grid">
      <article className="panel fundamental-panel">
        <SectionTitle eyebrow="FUNDAMENTAL CONTEXT" title="Supply & market structure" right={<span className="source-tag">{data?.data_coverage?.coin_gecko_fundamentals === 'available' ? 'COINGECKO · LIVE' : 'COINGECKO · UNAVAILABLE'}</span>}/>
        <p className="section-note">Slow-moving context. This information does not directly vote on the short-term signal.</p>
        <div className="fundamental-grid"><div><span>MARKET CAP</span><b>{money(data?.fundamental_context?.market_cap_usd, 0)}</b></div><div><span>24H VOLUME</span><b>{money(data?.fundamental_context?.total_volume_24h_usd, 0)}</b></div><div><span>CIRCULATING SUPPLY</span><b>{compact(data?.fundamental_context?.circulating_supply_btc)} BTC</b></div><div><span>MAX SUPPLY ISSUED</span><b>{data?.fundamental_context?.supply_issued_pct == null ? '—' : `${data.fundamental_context.supply_issued_pct}%`}</b></div></div>
        <div className="returns-row">{[['7D',data?.fundamental_context?.change_7d_pct],['30D',data?.fundamental_context?.change_30d_pct],['FROM ATH',data?.fundamental_context?.ath_drawdown_pct]].map(([name,val]) => <div key={name}><span>{name}</span><b className={val > 0 ? 'green-text' : val < 0 ? 'red-text' : ''}>{pct(val)}</b></div>)}</div>
      </article>
      <article className="panel news-panel">
        <SectionTitle eyebrow="CATALYST MONITOR" title="Bitcoin headlines" right={<span className="source-tag">{data?.news?.status || 'RSS · UNAVAILABLE'}</span>}/>
        <p className="section-note">Headlines are source-linked screening data, not fact-checked by this app. Theme tags are keyword heuristics; open the original report before relying on it.</p>
        <div className="news-list">{data?.news?.items?.length ? data.news.items.map((item, i) => <a className="news-item" href={item.url} target="_blank" rel="noreferrer" key={`${item.url}-${i}`}><div><span>{item.source} <i>·</i> {item.published_at ? new Date(item.published_at).toLocaleString([], { month:'short', day:'numeric', hour:'2-digit', minute:'2-digit' }) : 'time unavailable'}</span><b>{item.title}</b><div className="news-tags">{item.themes?.map(theme => <em key={theme}>{theme.replaceAll('_',' ')}</em>)}{item.risk_flag && <em className="risk-tag">risk flag</em>}</div></div><ExternalLink size={14}/></a>) : <div className="news-empty"><Newspaper size={21}/><span>{busy ? 'Loading headlines…' : 'No headlines available from configured feeds.'}</span></div>}</div>
        <div className="news-disclaimer"><Info size={14}/> RSS headlines may be delayed and are not a substitute for source verification.</div>
      </article>
    </section>

    <section className="panel backtest-panel">
      <SectionTitle eyebrow="HISTORICAL STRATEGY CHECK" title="How these rules behaved on past candles" right={<span className="source-tag">BINANCE · {backtestData?.candles_tested || '—'} CANDLES</span>}/>
      <p className="section-note">This is a historical simulation, not a forecast. It makes decisions only after a candle closes, enters at the next candle open, and applies a modeled 10 basis-point round-trip cost. It does not include news, fundamentals, funding, or variable market impact.</p>
      {backtestLoading ? <div className="news-empty">Loading historical Binance candles…</div> : backtestError ? <div className="backtest-error">Backtest unavailable: {backtestError}</div> : backtestData && <>
        <p className="backtest-period">Sample: {localStamp(backtestData.from_utc)} – {localStamp(backtestData.through_utc)} · {backtestData.interval} candles · {backtestData.trade_count} completed trades</p>
        <div className="backtest-metrics">
          <div><span>NET SIMULATED RETURN</span><b className={backtestData.net_return_pct > 0 ? 'green-text' : backtestData.net_return_pct < 0 ? 'red-text' : ''}>{pct(backtestData.net_return_pct)}</b></div>
          <div><span>WIN RATE</span><b>{backtestData.win_rate_pct == null ? '—' : `${backtestData.win_rate_pct}%`}</b></div>
          <div><span>MAX DRAWDOWN</span><b className="red-text">{pct(-backtestData.max_drawdown_pct)}</b></div>
          <div><span>PROFIT FACTOR</span><b>{backtestData.profit_factor ?? '—'}</b></div>
          <div><span>AVERAGE / TRADE</span><b>{backtestData.expectancy_pct_per_trade == null ? '—' : `${backtestData.expectancy_pct_per_trade.toFixed(3)}%`}</b></div>
        </div>
        <details className="backtest-details"><summary>Simulation rules and recent trades</summary>
          <div className="backtest-assumptions">{Object.entries(backtestData.assumptions).map(([key, value]) => <div key={key}><b>{key.replaceAll('_', ' ')}</b><span>{value}</span></div>)}</div>
          {backtestData.trades?.length > 0 && <div className="trade-table-wrap"><table className="trade-table"><thead><tr><th>Side</th><th>Entry time</th><th>Entry</th><th>Exit</th><th>Net return</th></tr></thead><tbody>{backtestData.trades.slice(-8).reverse().map((trade, index) => <tr key={`${trade.entry_time_utc}-${index}`}><td>{trade.side}</td><td>{localStamp(trade.entry_time_utc)}</td><td>{money(trade.entry_price)}</td><td>{trade.exit_reason.replace('_', ' ')}</td><td className={trade.net_return_pct > 0 ? 'green-text' : 'red-text'}>{pct(trade.net_return_pct)}</td></tr>)}</tbody></table></div>}
        </details>
      </>}
      <div className="backtest-caveat"><ShieldAlert size={14}/><span>Past results are not proof of future performance. Review the sample size and drawdown; this simulation does not establish a reliable win probability.</span></div>
    </section>

    <section className="panel paper-panel">
      <SectionTitle eyebrow="AUTONOMOUS SIMULATION · NO EXCHANGE ORDERS" title="Paper trading control room" right={<span className={`source-tag ${paper?.enabled ? 'plan-ready' : ''}`}>{paper?.enabled ? 'RUNNING · PAPER ONLY' : 'PAUSED · PAPER ONLY'}</span>}/>
      <p className="section-note">This engine can simulate entries and manage stops automatically using Binance Spot prices. It cannot access your exchange account or send real orders. Trading starts paused and only begins after you save limits and press Enable.</p>
      {paperError && <div className="backtest-error">{paperError}</div>}
      <div className="paper-summary">
        <div><span>VIRTUAL BALANCE</span><b>{money(paper?.balance_usdt)}</b></div>
        <div><span>ALL-TIME REALIZED P/L</span><b className={paper?.realized_pnl_usdt > 0 ? 'green-text' : paper?.realized_pnl_usdt < 0 ? 'red-text' : ''}>{money(paper?.realized_pnl_usdt)}</b></div>
        <div><span>DAILY P/L · UTC</span><b className={paper?.daily_pnl_usdt > 0 ? 'green-text' : paper?.daily_pnl_usdt < 0 ? 'red-text' : ''}>{money(paper?.daily_pnl_usdt)}</b></div>
        <div><span>LIVE PAPER MARK</span><b>{money(paper?.last_price)}</b><small>{paper?.last_price_at_utc ? `Binance Spot · ${localStamp(paper.last_price_at_utc)}` : 'Waiting for Binance price'}{paper?.last_price_source ? ` · ${new URL(paper.last_price_source).hostname}` : ''}</small></div>
      </div>
      <div className="paper-settings">
        <label>TIMEFRAME<select value={paperSettings.interval} onChange={e => setPaperSettings({ ...paperSettings, interval: e.target.value })}><option value="15m">15 minutes</option><option value="1h">1 hour</option><option value="4h">4 hours</option><option value="1d">1 day</option></select></label>
        <label>VIRTUAL START BALANCE · USDT<input type="number" min="100" step="100" value={paperSettings.starting_balance_usdt} onChange={e => setPaperSettings({ ...paperSettings, starting_balance_usdt: Number(e.target.value) })}/></label>
        <label>MAX PLANNED LOSS / TRADE · USDT<input type="number" min="1" step="1" value={paperSettings.risk_per_trade_usdt} onChange={e => setPaperSettings({ ...paperSettings, risk_per_trade_usdt: Number(e.target.value) })}/></label>
        <label>DAILY LOSS PAUSE · USDT<input type="number" min="1" step="5" value={paperSettings.daily_loss_limit_usdt} onChange={e => setPaperSettings({ ...paperSettings, daily_loss_limit_usdt: Number(e.target.value) })}/></label>
        <label>MAX EXPOSURE · % OF BALANCE<input type="number" min="1" max="100" step="5" value={paperSettings.max_exposure_pct} onChange={e => setPaperSettings({ ...paperSettings, max_exposure_pct: Number(e.target.value) })}/></label>
      </div>
      <div className="paper-actions">
        <button className="paper-secondary" disabled={paperBusy} onClick={() => paperRequest('/api/paper/settings', 'PUT', paperSettings)}>Save limits</button>
        {paper?.enabled ? <button className="paper-pause" disabled={paperBusy} onClick={() => paperRequest('/api/paper/pause')}>Pause new entries</button> : <button className="paper-enable" disabled={paperBusy} onClick={() => paperRequest('/api/paper/enable')}>Enable paper trading</button>}
        {paper?.open_position && <button className="paper-flatten" disabled={paperBusy} onClick={() => paperRequest('/api/paper/flatten')}>Close paper position & pause</button>}
      </div>
      <div className="paper-state"><span className={paper?.enabled ? 'live-dot' : 'preview-dot'}/><span>{paper?.status_message || 'Loading paper trader state…'}</span>{paper?.last_error && <small>Data error: {paper.last_error}</small>}</div>
      {paper?.open_position && <div className="paper-position"><div><span>OPEN SIMULATED POSITION</span><b className={paper.open_position.side === 'LONG' ? 'green-text' : 'red-text'}>{paper.open_position.side} BTC · {paper.open_position.quantity_btc} BTC</b></div><div><span>ENTRY / CURRENT MARK</span><b>{money(paper.open_position.entry_price)} / {money(paper.last_price)}</b></div><div><span>STOP / TARGET</span><b>{money(paper.open_position.stop_price)} / {money(paper.open_position.target_price)}</b></div><div><span>UNREALIZED P/L</span><b className={paper.unrealized_pnl_usdt > 0 ? 'green-text' : paper.unrealized_pnl_usdt < 0 ? 'red-text' : ''}>{money(paper.unrealized_pnl_usdt)}</b></div></div>}
      <p className="paper-footnote">Sizing targets the entered per-trade risk at the ATR stop and caps exposure at your setting. Stop gaps, price polling delays, and the fixed modeled 10 bp round-trip cost can make realized simulated loss differ from the limit. One position maximum; no leverage; news-risk flags, stale candles, or a failed CoinGecko price cross-check block new entries. A missing funding rate is recorded but does not itself block this paper strategy.</p>
      {paper?.recent_trades?.length > 0 && <details className="backtest-details"><summary>Paper trade journal ({paper.recent_trades.length} most recent)</summary><div className="trade-table-wrap"><table className="trade-table"><thead><tr><th>Closed</th><th>Side</th><th>Entry</th><th>Exit</th><th>Reason</th><th>Net P/L</th></tr></thead><tbody>{paper.recent_trades.map((trade, index) => <tr key={`${trade.closed_at_utc}-${index}`}><td>{localStamp(trade.closed_at_utc)}</td><td>{trade.side}</td><td>{money(trade.entry_price)}</td><td>{money(trade.exit_price)}</td><td>{trade.exit_reason.replaceAll('_', ' ')}</td><td className={trade.net_pnl_usdt > 0 ? 'green-text' : trade.net_pnl_usdt < 0 ? 'red-text' : ''}>{money(trade.net_pnl_usdt)}</td></tr>)}</tbody></table></div></details>}
    </section>

    <footer className="footer"><div><span className="footer-brand">SIGNAL<span>LAB</span></span><span>RESEARCH + PAPER SIM · NO EXCHANGE ORDERS</span></div><div><Clock3 size={13}/>{data?.analysis_generated_at_utc ? `Analysis refreshed ${new Date(data.analysis_generated_at_utc).toLocaleString()}` : 'Waiting for source data'}</div></footer>
    <div className="risk-banner"><ShieldAlert size={15}/><span>Signal is a rules-based research output, not a verified probability or guaranteed trade. Confirm linked news at its source; no order is placed.</span></div>
  </main>;
}
