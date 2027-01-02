/**
 * Boards — generic dashboard boards for Hermes.
 *
 * Board definitions live in `<hermes home>/boards/*.json` (read by the plugin's
 * Python backend). This desktop/Webapp half renders any board:
 *   - a "Boards" rail row (index of all boards, with tabs) at /boards
 *   - one rail row per board at /boards/<id> (registered from GET /boards)
 *   - ⌘K → "Open Boards"
 *
 * Each board = stats cards + sections (probes | list | table | markdown | links)
 * fed by named sources (probe, http_json, http_text, file, command).
 */

import {
  Badge,
  Button,
  Codicon,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  PALETTE_AREA,
  ROUTES_AREA,
  SIDEBAR_NAV_AREA,
  Skeleton,
  StatusDot,
  Tip,
  haptic,
  host,
  useQuery,
  useValue
} from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'boards'

const C = {
  primary: 'var(--ui-text-primary, var(--foreground))',
  secondary: 'var(--ui-text-secondary, var(--muted-foreground))',
  tertiary: 'var(--ui-text-tertiary, var(--muted-foreground))',
  stroke: 'var(--ui-stroke-secondary, var(--border))',
  accent: 'var(--ui-accent, var(--accent))',
  warn: 'var(--ds-warning, #b7791f)',
  danger: 'var(--destructive, #d9534f)',
  softBg: 'color-mix(in srgb, var(--foreground, currentColor) 4%, transparent)',
  hoverBg: 'color-mix(in srgb, var(--foreground, currentColor) 7%, transparent)'
}

let refreshBoardNav = () => {}
let relayoutNow = () => {}

const cardStyle = {
  border: `1px solid ${C.stroke}`,
  borderRadius: 12,
  background: C.softBg,
  padding: '16px 18px',
  boxSizing: 'border-box'
}

// Layout wireframe: one spacing scale, one scroll height for section bodies.
const SCROLL_MAX = { list: 340, table: 340, markdown: 320, links: 320 }
const scrollCap = (section, kind) => Number(section && section.maxHeight) || SCROLL_MAX[kind] || 340
// Card-grid boards cap section bodies (equal-height cards); page-like tabbed
// boards let sections run full length unless the JSON sets an explicit maxHeight.
const capProps = (section, kind, capped = true) => {
  const max = capped === false ? Number(section && section.maxHeight) || 0 : scrollCap(section, kind)
  return max ? { maxHeight: max, overflowY: 'auto', paddingRight: 4, marginRight: -4 } : {}
}

function fmtAge(sec) {
  const s = Math.max(0, Number(sec) || 0)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  return `${Math.floor(s / 3600)}h ago`
}

function fmtWhen(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

function pick(data, path) {
  if (path === undefined || path === null || path === '' || path === '.') return data
  let cur = data
  for (const part of String(path).split('.')) {
    if (cur === null || cur === undefined) return undefined
    if (Array.isArray(cur)) cur = cur[Number(part)]
    else if (typeof cur === 'object') cur = cur[part]
    else return undefined
  }
  return cur
}

function display(value) {
  if (value === undefined || value === null || value === '') return '—'
  if (typeof value === 'boolean') return value ? 'yes' : 'no'
  if (typeof value === 'number') return Number.isInteger(value) ? value.toLocaleString() : String(Math.round(value * 100) / 100)
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

const TONE_COLORS = { default: C.primary, accent: C.accent, warn: C.warn, danger: C.danger, muted: C.secondary, good: C.primary }

function emptyNote(text) {
  return jsx('div', { style: { fontSize: 12.5, color: C.tertiary }, children: text })
}

function errorNote(text) {
  return jsx('div', { style: { fontSize: 12.5, color: C.danger, lineHeight: 1.45 }, children: text })
}

function renderInline(text, openExternal, keyPrefix) {
  const parts = String(text || '').split(/(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`\n]+`|\[[^\]]+\]\([^)]+\)|https?:\/\/[^\s<)]+)/g)
  const out = []
  parts.forEach((part, i) => {
    if (!part) return
    const key = `${keyPrefix}-${i}`
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      out.push(jsx('strong', { style: { color: C.primary, fontWeight: 620 }, children: part.slice(2, -2) }, key))
    } else if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
      out.push(
        jsx('code', { style: { fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: '0.9em', padding: '1px 5px', borderRadius: 4, background: C.hoverBg, color: C.primary }, children: part.slice(1, -1) }, key)
      )
    } else if (part.startsWith('[')) {
      const m = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(part)
      if (m) {
        out.push(
          jsx('span', {
            role: 'link', tabIndex: 0,
            onClick: () => openExternal && openExternal(m[2]),
            onKeyDown: e => { if (e.key === 'Enter' && openExternal) openExternal(m[2]) },
            style: { color: C.accent, cursor: 'pointer', textDecoration: 'underline', textUnderlineOffset: 2 },
            children: m[1]
          }, key)
        )
      } else out.push(part)
    } else if (/^https?:\/\//.test(part)) {
      let url = part
      let trail = ''
      while (/[.,;:)\]]$/.test(url)) {
        trail = url.slice(-1) + trail
        url = url.slice(0, -1)
      }
      out.push(
        jsx('span', {
          role: 'link', tabIndex: 0,
          onClick: () => openExternal && openExternal(url),
          onKeyDown: e => { if (e.key === 'Enter' && openExternal) openExternal(url) },
          style: { color: C.accent, cursor: 'pointer', textDecoration: 'underline', textUnderlineOffset: 2, wordBreak: 'break-all' },
          children: url
        }, key)
      )
      if (trail) out.push(trail)
    } else if (part.startsWith('*') && part.endsWith('*') && part.length > 2) {
      out.push(jsx('em', { children: part.slice(1, -1) }, key))
    } else out.push(part)
  })
  return out
}

/** Small markdown renderer for board text: headings, bold/italic/code, lists, links, fenced code, hr. */
function Markdown({ text, openExternal }) {
  const lines = String(text || '').split('\n')
  const blocks = []
  let para = []
  let list = null
  let fence = null
  const flushPara = () => {
    if (para.length) {
      blocks.push({ type: 'p', text: para.join(' ') })
      para = []
    }
  }
  const flushList = () => {
    if (list) {
      blocks.push({ type: 'list', ordered: list.ordered, items: list.items })
      list = null
    }
  }
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, '')
    const t = line.trim()
    if (fence !== null) {
      if (t.startsWith('```')) {
        blocks.push({ type: 'code', text: fence })
        fence = null
      } else fence += (fence ? '\n' : '') + line
      continue
    }
    if (t.startsWith('```')) {
      flushPara(); flushList(); fence = ''; continue
    }
    if (!t) {
      flushPara(); flushList(); continue
    }
    const h = /^(#{1,4})\s+(.*)$/.exec(t)
    if (h) {
      flushPara(); flushList(); blocks.push({ type: 'h', level: h[1].length, text: h[2] }); continue
    }
    if (/^([-*_]){3,}$/.test(t)) {
      flushPara(); flushList(); blocks.push({ type: 'hr' }); continue
    }
    const ul = /^[-*•]\s+(.*)$/.exec(t)
    const ol = /^\d+[.)]\s+(.*)$/.exec(t)
    if (ul || ol) {
      flushPara()
      const ordered = Boolean(ol)
      if (!list || list.ordered !== ordered) {
        flushList()
        list = { ordered, items: [] }
      }
      list.items.push((ul || ol)[1])
      continue
    }
    if (list && /^\s{2,}/.test(line) && list.items.length) {
      list.items[list.items.length - 1] += ' ' + t
      continue
    }
    flushList()
    para.push(t)
  }
  flushPara(); flushList()
  if (fence !== null) blocks.push({ type: 'code', text: fence })
  if (blocks.length === 0) return emptyNote('(empty)')

  const headingStyles = [
    { fontSize: 17, fontWeight: 650, letterSpacing: '-0.01em' },
    { fontSize: 14.5, fontWeight: 620 },
    { fontSize: 12, fontWeight: 620, textTransform: 'uppercase', letterSpacing: '0.06em', color: C.tertiary },
    { fontSize: 12, fontWeight: 600, color: C.secondary }
  ]
  return jsx('div', {
    style: { display: 'flex', flexDirection: 'column', gap: 8 },
    children: blocks.map((b, i) => {
      if (b.type === 'h') {
        return jsx('div', { style: { color: C.primary, lineHeight: 1.3, marginTop: i === 0 ? 0 : 4, ...headingStyles[Math.min(3, b.level - 1)] }, children: renderInline(b.text, openExternal, `mh-${i}`) }, `mb-${i}`)
      }
      if (b.type === 'hr') {
        return jsx('div', { style: { borderTop: `1px solid ${C.stroke}`, margin: '2px 0' } }, `mb-${i}`)
      }
      if (b.type === 'code') {
        return jsx('pre', {
          style: { margin: 0, padding: '10px 12px', borderRadius: 8, background: C.softBg, border: `1px solid ${C.stroke}`, fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: 11.5, lineHeight: 1.5, color: C.primary, overflowX: 'auto', whiteSpace: 'pre' },
          children: b.text
        }, `mb-${i}`)
      }
      if (b.type === 'list') {
        const Tag = b.ordered ? 'ol' : 'ul'
        return jsx(Tag, {
          style: { margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 4 },
          children: b.items.map((it, j) => jsx('li', { style: { fontSize: 13, lineHeight: 1.55, color: C.secondary }, children: renderInline(it, openExternal, `ml-${i}-${j}`) }, `mli-${j}`))
        }, `mb-${i}`)
      }
      return jsx('p', { style: { margin: 0, fontSize: 13, lineHeight: 1.6, color: C.secondary }, children: renderInline(b.text, openExternal, `mp-${i}`) }, `mb-${i}`)
    })
  })
}

function Stat({ label, value, hint, tone, onClick }) {
  const valueColor = TONE_COLORS[tone] || C.primary
  return jsxs('div', {
    onClick,
    role: onClick ? 'button' : undefined,
    tabIndex: onClick ? 0 : undefined,
    onKeyDown: onClick ? e => { if (e.key === 'Enter' || e.key === ' ') onClick() } : undefined,
    style: { ...cardStyle, height: '100%', minWidth: 0, padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: 4, cursor: onClick ? 'pointer' : undefined },
    children: [
      jsx('div', { style: { fontSize: 10.5, fontWeight: 600, color: C.tertiary, textTransform: 'uppercase', letterSpacing: '0.07em', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, children: label }),
      jsx('div', { style: { fontSize: 24, fontWeight: 650, color: valueColor, lineHeight: 1.2, letterSpacing: '-0.02em', fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, children: value }),
      hint
        ? jsx('div', { style: { fontSize: 11.5, color: C.tertiary, lineHeight: 1.35, overflow: 'hidden', display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', minHeight: 16 }, children: hint })
        : jsx('div', { style: { minHeight: 16 } })
    ]
  })
}

function Card({ title, subtitle, icon, right, children, collapsible = false, collapsed = false, onToggle }) {
  const head = jsxs('div', {
    role: collapsible ? 'button' : undefined,
    tabIndex: collapsible ? 0 : undefined,
    'aria-expanded': collapsible ? !collapsed : undefined,
    onClick: collapsible && onToggle ? onToggle : undefined,
    onKeyDown:
      collapsible && onToggle
        ? e => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault()
              onToggle()
            }
          }
        : undefined,
    style: {
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'space-between',
      gap: 8,
      minHeight: 34,
      flex: '0 0 auto',
      cursor: collapsible ? 'pointer' : undefined,
      userSelect: collapsible ? 'none' : undefined
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 7, minWidth: 0 },
        children: [
          collapsible
            ? jsx('span', { key: 'ch', 'aria-hidden': 'true', style: { fontSize: 11, color: C.tertiary, width: 11, flex: '0 0 auto', lineHeight: '14px' }, children: collapsed ? '▸' : '▾' })
            : null,
          !collapsible && icon ? jsx(Codicon, { key: 'ic', name: icon, size: 13, style: { color: C.tertiary, flex: '0 0 auto' } }) : null,
          jsxs('div', {
            style: { minWidth: 0 },
            children: [
              jsx('div', {
                style: { fontSize: 11, fontWeight: 600, color: C.secondary, textTransform: 'uppercase', letterSpacing: '0.07em', lineHeight: '14px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
                children: title
              }),
              subtitle
                ? jsx('div', { style: { fontSize: 11.5, color: C.tertiary, marginTop: 2, lineHeight: '14px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, children: subtitle })
                : null
            ]
          })
        ]
      }),
      right || null
    ]
  })
  return jsxs('div', {
    style: { ...cardStyle, height: collapsed ? 'auto' : '100%', display: 'flex', flexDirection: 'column', gap: 10, minWidth: 0, ...(collapsed ? { paddingBottom: 12 } : {}) },
    children: [head, collapsed ? null : jsx('div', { style: { flex: '1 1 auto', minHeight: 0, display: 'flex', flexDirection: 'column', minWidth: 0 }, children })]
  })
}

function HoverRow({ onActivate, children, style }) {
  const [hover, setHover] = useState(false)
  return jsxs('div', {
    role: onActivate ? 'button' : undefined,
    tabIndex: onActivate ? 0 : undefined,
    onClick: onActivate || undefined,
    onKeyDown: onActivate
      ? e => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            onActivate()
          }
        }
      : undefined,
    onMouseEnter: () => setHover(true),
    onMouseLeave: () => setHover(false),
    style: {
      display: 'flex',
      alignItems: 'baseline',
      gap: 8,
      fontSize: 12,
      lineHeight: 1.45,
      borderRadius: 6,
      padding: '4px 6px',
      margin: '-2px -6px',
      cursor: onActivate ? 'pointer' : undefined,
      background: hover && onActivate ? C.hoverBg : 'transparent',
      ...(style || {})
    },
    children: typeof children === 'function' ? children(hover) : children
  })
}

function sourceError(src) {
  return src && src.ok === false ? src.error || 'source failed' : ''
}

function Probes({ src }) {
  if (!src) return emptyNote('No source configured.')
  if (!src.ok) return errorNote(src.error || 'source failed')
  const list = Array.isArray(src.data) ? src.data : [src.data]
  return jsx('div', {
    style: { display: 'flex', flexWrap: 'wrap', gap: 8 },
    children: list.map((p, i) =>
      jsxs(
        'div',
        {
          style: { display: 'inline-flex', alignItems: 'center', gap: 7, padding: '6px 11px', borderRadius: 999, border: `1px solid ${C.stroke}`, background: 'color-mix(in srgb, var(--foreground, currentColor) 2.5%, transparent)' },
          children: [
            jsx(StatusDot, { key: 'd', tone: p.ok ? 'good' : 'bad' }),
            jsx('span', { key: 'n', style: { fontSize: 12, fontWeight: 550, color: C.primary }, children: p.name || p.url }),
            jsx('span', { key: 'm', style: { fontSize: 11.5, color: p.ok ? C.tertiary : C.danger }, children: p.ok ? `HTTP ${p.status} · ${p.ms} ms` : p.error || `HTTP ${p.status || 'ERR'}` })
          ]
        },
        `probe-${i}`
      )
    )
  })
}

function ListSection({ section, src, openExternal, onOpenDetail, onOpenTab, capped = true }) {
  if (!src) return emptyNote('No source configured.')
  if (!src.ok) return errorNote(src.error || 'source failed')
  const rows = pick(src.data, section.path)
  if (!Array.isArray(rows)) return emptyNote('Source returned no list at the configured path.')
  if (rows.length === 0) return emptyNote(section.empty || 'Nothing to show.')
  const map = section.item || {}
  const limit = Number(section.limit) || 20
  const subParts = Array.isArray(map.subtitle) ? map.subtitle : map.subtitle ? [map.subtitle] : []
  const variants = map.badgeVariants || {}
  return jsx('div', {
    style: { display: 'flex', flexDirection: 'column', ...capProps(section, 'list', capped) },
    children: rows.slice(0, limit).map((row, i) => {
      const title = display(pick(row, map.title || 'title'))
      const subtitle = subParts
        .map(p => pick(row, p))
        .filter(v => v !== undefined && v !== null && v !== '')
        .map(display)
        .join(' · ')
      const meta = map.meta ? display(pick(row, map.meta)) : ''
      const badge = map.badge ? pick(row, map.badge) : undefined
      const url = map.url ? pick(row, map.url) : undefined
      const detail = map.detail && typeof map.detail === 'object' ? map.detail : null
      let open
      let actionIcon = 'eye'
      const tabTarget = map.tab ? pick(row, map.tab) : null
      if (typeof url === 'string' && /^https?:\/\//.test(url)) { open = () => openExternal(url); actionIcon = 'link-external' }
      else if (typeof tabTarget === 'string' && tabTarget && onOpenTab) { open = () => onOpenTab(tabTarget); actionIcon = 'arrow-right' }
      else if (detail && onOpenDetail) {
        let params = null
        if (detail.params && typeof detail.params === 'object') {
          const built = {}
          for (const [k, field] of Object.entries(detail.params)) {
            const v = pick(row, field)
            if (v !== undefined && v !== null && v !== '') built[k] = v
          }
          if (Object.keys(built).length > 0) params = built
        } else {
          const param = detail.param || 'id'
          const value = pick(row, detail.valuePath || param)
          if (value !== undefined && value !== null && value !== '') params = { [param]: value }
        }
        if (params) {
          open = () => onOpenDetail({ source: detail.source, params, title, render: detail.render || 'text' })
        }
      }
      const badgeVariant = badge !== undefined && badge !== null && badge !== '' ? variants[display(badge)] || 'outline' : 'outline'
      return jsx(
        HoverRow,
        {
          onActivate: open,
          style: { padding: '8px 8px', margin: '0 -8px', borderRadius: 6, borderTop: i === 0 ? undefined : `1px solid ${C.stroke}`, alignItems: 'center' },
          children: hover =>
            jsxs('div', {
              style: { display: 'flex', alignItems: 'center', gap: 10, flex: '1 1 auto', minWidth: 0 },
              children: [
                jsxs('div', { key: 't', style: { flex: '1 1 auto', minWidth: 0 }, children: [
                  jsx('div', { key: 'ti', style: { fontSize: 13, fontWeight: 520, color: hover ? C.accent : C.primary, lineHeight: 1.35, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: title }),
                  subtitle || meta
                    ? jsx('div', { key: 'su', style: { fontSize: 11.5, color: C.tertiary, marginTop: 3, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: [subtitle, meta].filter(Boolean).join('  ·  ') })
                    : null
                ] }),
                badge !== undefined && badge !== null && badge !== ''
                  ? jsx(Badge, { key: 'b', variant: badgeVariant, size: 'xs', children: display(badge) })
                  : null,
                open
                  ? jsx(Codicon, { key: 'ic', name: actionIcon, size: 13, style: { color: hover ? C.accent : C.tertiary, flex: '0 0 auto' } })
                  : null
              ]
            })
        },
        `row-${i}`
      )
    })
  })
}

function Sparkline({ rows, color }) {
  const pts = (Array.isArray(rows) ? rows : []).map(r => Number(r && r.value)).filter(Number.isFinite)
  if (pts.length < 2) return null
  const W = 240, H = 44, pad = 2
  const min = Math.min(...pts), max = Math.max(...pts), span = max - min || 1
  const xs = i => pad + (W - 2 * pad) * (i / (pts.length - 1))
  const ys = v => H - pad - (H - 2 * pad) * ((v - min) / span)
  const line = pts.map((v, i) => `${i ? 'L' : 'M'}${xs(i).toFixed(1)} ${ys(v).toFixed(1)}`).join(' ')
  const area = `${line} L ${xs(pts.length - 1).toFixed(1)} ${H - pad} L ${xs(0).toFixed(1)} ${H - pad} Z`
  return jsxs('svg', {
    viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none', role: 'img',
    style: { width: '100%', height: H, display: 'block' },
    children: [
      jsx('path', { key: 'a', d: area, fill: `color-mix(in srgb, ${color} 14%, transparent)` }),
      jsx('path', { key: 'l', d: line, fill: 'none', stroke: color, strokeWidth: 1.8, strokeLinejoin: 'round', strokeLinecap: 'round', vectorEffect: 'non-scaling-stroke' }),
      jsx('circle', { key: 'd', cx: xs(pts.length - 1), cy: ys(pts[pts.length - 1]), r: 2.4, fill: color })
    ]
  })
}

function CardsSection({ section, src, openExternal, onOpenDetail, capped = true }) {
  if (!src) return emptyNote('No source configured.')
  if (!src.ok) return errorNote(src.error || 'source failed')
  const rows = pick(src.data, section.path)
  if (!Array.isArray(rows) || rows.length === 0) return emptyNote(section.empty || 'Nothing to show.')
  const map = section.item || {}
  const detail = map.detail && typeof map.detail === 'object' ? map.detail : null
  const limit = Number(section.limit) || 60
  const openFor = row => {
    if (!detail || !onOpenDetail) return null
    let params = null
    if (detail.params && typeof detail.params === 'object') {
      const built = {}
      for (const [k, field] of Object.entries(detail.params)) {
        const v = pick(row, field)
        if (v !== undefined && v !== null && v !== '') built[k] = v
      }
      if (Object.keys(built).length > 0) params = built
    } else {
      const param = detail.param || 'id'
      const value = pick(row, detail.valuePath || param)
      if (value !== undefined && value !== null && value !== '') params = { [param]: value }
    }
    if (!params) return null
    return () => onOpenDetail({ source: detail.source, params, title: display(pick(row, map.title || 'title')), render: detail.render || 'text' })
  }
  return jsx('div', {
    style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(300px, 100%), 1fr))', gap: 14, alignItems: 'stretch' },
    children: rows.slice(0, limit).map((row, i) => {
      const open = openFor(row)
      const tone = TONE_COLORS[row.tone] || C.accent
      const pct = Number(row.pct)
      const pctShown = Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : null
      const badge = row.badge !== undefined && row.badge !== null && row.badge !== '' ? display(row.badge) : null
      const metrics = Array.isArray(row.metrics) ? row.metrics : []
      return jsx(HoverRow, {
        onActivate: open || undefined,
        style: { padding: 0, margin: 0, borderRadius: 10, alignItems: 'stretch', flexDirection: 'column', gap: 0, fontSize: 12, lineHeight: 1.4 },
        children: hover => jsxs('div', {
          style: {
            display: 'flex', flexDirection: 'column', gap: 10, flex: '1 1 auto', minWidth: 0, boxSizing: 'border-box',
            padding: '14px 15px', borderRadius: 10, height: '100%',
            border: `1px solid ${hover && open ? C.accent : C.stroke}`,
            background: hover && open ? C.hoverBg : C.softBg
          },
          children: [
            jsxs('div', { key: 'h', style: { display: 'flex', alignItems: 'flex-start', gap: 8, minWidth: 0 }, children: [
              jsx('div', { key: 't', style: { flex: '1 1 auto', minWidth: 0, fontSize: 13.5, fontWeight: 600, color: C.primary, lineHeight: 1.35, ...clamp(2) }, children: display(pick(row, map.title || 'title')) }),
              badge ? jsx(Badge, { key: 'b', variant: row.tone === 'danger' ? 'destructive' : row.tone === 'warn' ? 'warn' : 'outline', size: 'xs', children: badge }) : null
            ] }),
            row.subtitle ? jsx('div', { key: 's', style: { fontSize: 11.5, color: C.tertiary, ...clamp(2) }, children: display(row.subtitle) }) : null,
            pctShown !== null
              ? jsxs('div', { key: 'p', style: { display: 'flex', alignItems: 'center', gap: 10 }, children: [
                  jsx('span', { key: 'n', style: { fontSize: 22, fontWeight: 650, color: row.tone === 'default' || !row.tone ? C.accent : tone, fontVariantNumeric: 'tabular-nums', lineHeight: 1 }, children: `${Math.round(pct)}%` }),
                  jsx('span', { key: 'bar', style: { flex: '1 1 auto', height: 6, borderRadius: 999, background: `color-mix(in srgb, ${C.stroke} 80%, transparent)`, overflow: 'hidden' }, children:
                    jsx('span', { style: { display: 'block', width: `${pctShown}%`, height: '100%', borderRadius: 999, background: row.tone === 'default' || !row.tone ? C.accent : tone } })
                  })
                ] })
              : null,
            metrics.length
              ? jsx('div', { key: 'm', style: { display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', columnGap: 10, rowGap: 8 }, children: metrics.map((m, mi) => jsxs('div', { key: `m-${mi}`, style: { display: 'flex', flexDirection: 'column', gap: 1, minWidth: 0 }, children: [
                  jsx('span', { style: { fontSize: 10, color: C.tertiary, textTransform: 'uppercase', letterSpacing: '0.05em', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, children: m[0] }),
                  jsx('span', { style: { fontSize: 12.5, fontWeight: 600, color: C.primary, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, children: m[1] })
                ] })) })
              : null,
            Array.isArray(row.spark) && row.spark.length > 1
              ? jsxs('div', { key: 'sp', style: { marginTop: 'auto', display: 'flex', flexDirection: 'column', gap: 4 }, children: [
                  jsx(Sparkline, { rows: row.spark, color: row.tone === 'default' || !row.tone ? C.accent : tone }),
                  jsx('div', { key: 'c', style: { fontSize: 10.5, color: C.tertiary }, children: row.spark_label || '' })
                ] })
              : null
          ]
        })
      }, `card-${i}`)
    })
  })
}

function TableSection({ section, src, capped = true }) {
  if (!src) return emptyNote('No source configured.')
  if (!src.ok) return errorNote(src.error || 'source failed')
  const rows = pick(src.data, section.path)
  const columns = section.columns || []
  if (!Array.isArray(rows) || columns.length === 0) {
    return emptyNote('Source returned no table rows.')
  }
  if (rows.length === 0) return emptyNote(section.empty || 'Nothing to show.')
  const limit = Number(section.limit) || 25
  return jsx('div', {
    style: { overflowX: 'auto', ...capProps(section, 'table', capped) },
    children: jsxs('table', {
      style: { borderCollapse: 'collapse', fontSize: 12.5, width: '100%' },
      children: [
        jsx('thead', {
          key: 'h',
          children: jsx('tr', {
            children: columns.map((c, i) =>
              jsx('th', {
                style: { padding: '0 12px 8px 0', textAlign: c.align || 'left', color: C.tertiary, fontWeight: 600, fontSize: 10.5, textTransform: 'uppercase', letterSpacing: '0.07em', borderBottom: `1px solid ${C.stroke}`, whiteSpace: 'nowrap' },
                children: c.label || c.key
              }, `h-${i}`)
            )
          })
        }),
        jsx('tbody', {
          key: 'b',
          children: rows.slice(0, limit).map((row, ri) =>
            jsx('tr', {
              children: columns.map((c, ci) =>
                jsx('td', {
                  style: {
                    padding: '9px 12px 9px 0',
                    textAlign: c.align || 'left',
                    verticalAlign: 'top',
                    borderTop: ri === 0 ? 'none' : `1px solid ${C.stroke}`,
                    color: ci === 0 ? C.primary : C.secondary,
                    fontWeight: ci === 0 ? 520 : 400,
                    lineHeight: 1.45,
                    fontVariantNumeric: c.align === 'right' ? 'tabular-nums' : undefined
                  },
                  children: display(pick(row, c.key))
                }, `c-${ri}-${ci}`)
              )
            }, `r-${ri}`)
          )
        })
      ]
    })
  })
}

function MarkdownSection({ section, src, openExternal, capped = true }) {
  if (!src) return emptyNote('No source configured.')
  if (!src.ok) return errorNote(src.error || 'source failed')
  let text = section.text || ''
  if (!text) {
    const picked = pick(src.data, section.path)
    if (typeof picked === 'string') text = picked
    else if (picked && typeof picked.text === 'string') text = picked.text
    else if (typeof src.data === 'string') text = src.data
    else if (src.data && typeof src.data.text === 'string') text = src.data.text
  }
  const limit = Number(section.maxChars) || 12000
  if (text.length > limit) text = `${text.slice(0, limit)}\n…`
  return jsx('div', {
    style: capProps(section, 'markdown', capped),
    children: jsx(Markdown, { text: text || '', openExternal })
  })
}

function LinksSection({ section, src, openExternal, capped = true }) {
  let items = section.items
  if (!Array.isArray(items) && src && src.ok) {
    const picked = pick(src.data, section.path)
    if (Array.isArray(picked)) items = picked
  }
  if (!Array.isArray(items) || items.length === 0) {
    const err = sourceError(src)
    return err ? errorNote(err) : emptyNote('No links.')
  }
  return jsx('div', {
    style: { display: 'flex', flexDirection: 'column', ...capProps(section, 'links', capped) },
    children: items.map((it, i) =>
      jsx(HoverRow, {
        onActivate: () => openExternal(it.url),
        style: { padding: '8px 8px', margin: '0 -8px', alignItems: 'center', borderTop: i === 0 ? undefined : `1px solid ${C.stroke}` },
        children: hover =>
          jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 8, flex: '1 1 auto', minWidth: 0 }, children: [
            jsxs('div', { key: 't', style: { flex: '1 1 auto', minWidth: 0 }, children: [
              jsx('div', { key: 'l', style: { fontSize: 13, fontWeight: 520, color: hover ? C.accent : C.primary, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: it.label || it.url }),
              it.description ? jsx('div', { key: 'd', style: { fontSize: 11.5, color: C.tertiary, marginTop: 2 }, children: it.description }) : null
            ] }),
            jsx(Codicon, { key: 'ic', name: 'link-external', size: 13, style: { color: hover ? C.accent : C.tertiary, flex: '0 0 auto' } })
          ] })
      }, `lnk-${i}`)
    )
  })
}

// Exact child-row alignment in the sidebar. The nav row is: 8px padding +
// 16px icon (size-4) + 8px gap + title, so each nesting level is 24px (1.5rem).
// Injecting our own classes (via the codicon name suffix) indents the whole
// 16px icon box, keeping the icon→title gap identical to the VM row.
// Sidebar row indentation. The app's portal shell renders plugin rail rows as
// `button.portal-nav-row > span.portal-nav-row-icon + span.portal-nav-row-label`
// (padding 8px + 16px icon + 10px gap at full width), so one nesting level is
// `icon + gap`. Indent the row's icon WRAPPER by that amount (which moves the
// label too) via CSS targeted at the row; the icon itself is left untouched so
// its pixel/tabler twin still resolves. Classic-shell rows use data-tour ids.
let navStyleEl = null
function applyNavIndentCss(css) {
  try {
    if (typeof document === 'undefined') return
    if (!navStyleEl || !navStyleEl.isConnected) {
      navStyleEl = document.getElementById('hermes-boards-nav-style')
      if (!navStyleEl) {
        const host = document.head || document.documentElement
        if (!host) return
        navStyleEl = document.createElement('style')
        navStyleEl.id = 'hermes-boards-nav-style'
        host.appendChild(navStyleEl)
      }
    }
    if (navStyleEl.textContent !== css) navStyleEl.textContent = css
  } catch (err) {}
}
function cssAttr(value) {
  return String(value == null ? '' : value).replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/\n/g, ' ')
}

const COLLAPSED_KEY = 'boards.collapsedGroups'

function readCollapsed() {
  try {
    return JSON.parse(localStorage.getItem(COLLAPSED_KEY)) || {}
  } catch (err) {
    return {}
  }
}

function toggleCollapsed(groupSlug) {
  const cur = readCollapsed()
  if (cur[groupSlug]) delete cur[groupSlug]
  else cur[groupSlug] = true
  try {
    localStorage.setItem(COLLAPSED_KEY, JSON.stringify(cur))
  } catch (err) {}
}

const COLLAPSED_SECTIONS_KEY = 'boards.collapsedSections'

function readCollapsedSections() {
  try {
    const v = JSON.parse(localStorage.getItem(COLLAPSED_SECTIONS_KEY))
    return v && typeof v === 'object' ? v : {}
  } catch (err) {
    return {}
  }
}

function sectionCollapseKey(boardId, tab, section, index) {
  return `${boardId || 'board'}|${tab || ''}|${section && section.title ? section.title : `sec-${index}`}`
}

/** Route target for a VM/host group header row: clicking it toggles that
 *  group's collapse state (persisted) and returns to the Boards index. */
let lastGroupToggle = { slug: '', at: 0 }

function ToggleGroupPage({ groupSlug }) {
  useEffect(() => {
    const now = Date.now()
    if (lastGroupToggle.slug === groupSlug && now - lastGroupToggle.at < 350) return
    lastGroupToggle = { slug: groupSlug, at: now }
    toggleCollapsed(groupSlug)
    try {
      relayoutNow()
    } catch (err) {}
    host.navigate('/boards')
  }, [groupSlug])
  return null
}

function currentAgent() {
  try {
    const v = host.state && host.state.profile && typeof host.state.profile.get === 'function' ? host.state.profile.get() : undefined
    return v || undefined
  } catch (err) {
    return undefined
  }
}

function useAgentProfile() {
  let v
  try {
    v = useValue(host.state.profile)
  } catch (err) {
    v = undefined
  }
  return v || undefined
}

function withAgent(url, agent) {
  if (!agent) return url
  return `${url}${url.includes('?') ? '&' : '?'}agent=${encodeURIComponent(agent)}`
}

function slugifyKey(text) {
  return String(text || '').replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'x'
}

function routeForBoard(target, boardId) {
  if (!target) return `/boards/${boardId}`
  return `/boards/v/${encodeURIComponent(target.connectionId || 'local')}/${encodeURIComponent(target.routeProfile || 'default')}/${encodeURIComponent(boardId)}`
}

async function callPluginApi(target, rest, path, opts = {}) {
  const canBridge = typeof window !== 'undefined' && window.hermesDesktop && typeof window.hermesDesktop.api === 'function'
  if (target && canBridge && (target.connectionId || target.routeProfile)) {
    const request = { path: `/api/plugins/boards${path}`, method: opts.method || 'GET' }
    if (opts.body !== undefined) request.body = opts.body
    if (target.connectionId) request.connectionId = target.connectionId
    if (target.routeProfile) request.profile = target.routeProfile
    try {
      return await window.hermesDesktop.api(request)
    } catch (err) {
      // NEVER fall back to the focused agent's ctx.rest here: that would answer
      // for the wrong VM (e.g. a device without the plugin would show the
      // focused remote's boards and duplicate every row). Fail this target.
      return { ok: false, error: (err && err.message) || String(err), __targetError: true }
    }
  }
  return rest(path, opts)
}

function targetApi(target, rest, fallbackAgent) {
  const agent = target ? target.agent : fallbackAgent || currentAgent()
  return (path, opts) => callPluginApi(target || null, rest, withAgent(path, agent), opts)
}

async function discoverTargets() {
  try {
    if (host.agents && typeof host.agents === 'function') {
      const roster = await host.agents()
      const rows = (roster && roster.agents) || []
      if (rows.length) {
        return rows.map(a => ({
          connectionId: a.connectionId || '',
          label: a.connectionLabel || a.connectionId || '',
          routeProfile: a.profile || 'default',
          agent: a.targetProfile || a.profile || 'default',
          handle: a.handle || a.profile || 'default',
          kind: a.connectionKind || ''
        }))
      }
    }
  } catch (err) {}
  const cur = currentAgent() || 'default'
  return [{ connectionId: '', label: '', routeProfile: cur, agent: cur, handle: cur, kind: '' }]
}

async function collectAllBoards(rest) {
  const targets = await discoverTargets()
  const conns = new Map()
  for (const t of targets) {
    const key = `${t.connectionId || ''}::${t.label || ''}`
    if (!conns.has(key)) conns.set(key, { key, connectionId: t.connectionId, label: t.label, kind: t.kind, agents: [] })
    conns.get(key).agents.push(t)
  }
  const groups = Array.from(conns.values()).map(g => ({ ...g, _state: { seen: new Map(), perAgent: [] } }))
  await Promise.all(
    groups.map(async g => {
      for (const t of g.agents) {
        let res = null
        try {
          res = await callPluginApi({ connectionId: t.connectionId, routeProfile: t.routeProfile, agent: t.agent }, rest, withAgent('/boards', t.agent))
        } catch (err) {
          res = null
        }
        const boards = (res && Array.isArray(res.boards) && res.boards) || []
        g._state.perAgent.push({ target: t, handle: t.handle, agent: t.agent, ok: Boolean(res && res.ok), boards })
        for (const b of boards) {
          if (!b || !b.id) continue
          if (!g._state.seen.has(b.id)) g._state.seen.set(b.id, b)
        }
      }
    })
  )
  return groups.map(g => {
    const assigned = g._state.perAgent.map(pa => ({ ...pa, boards: [] }))
    for (const b of g._state.seen.values()) {
      const scoped = Array.isArray(b.agents) ? b.agents.filter(x => x && x !== '*') : []
      let dest = null
      if (scoped.length) dest = assigned.find(pa => scoped.includes(pa.agent)) || assigned[0]
      else dest = assigned.find(pa => pa.agent === 'default') || assigned[0]
      if (dest) dest.boards.push(b)
    }
    const ordered = assigned
      .filter(pa => pa.boards.length > 0 || pa.ok)
      .map((pa, idx) => ({ ...pa, idx }))
      .sort((a, b) => (a.agent === 'default' ? 0 : 1) - (b.agent === 'default' ? 0 : 1) || a.idx - b.idx)
    return { key: g.key, connectionId: g.connectionId, label: g.label || 'Local', agents: ordered }
  })
}

function shorten(text, n) {
  const t = String(text)
  return t.length > n ? `${t.slice(0, n - 1)}…` : t
}

const CHART_PALETTE = [
  'var(--ui-accent, var(--accent))',
  '#7c9cff',
  '#f6a94a',
  '#4fb286',
  '#d96c6c',
  '#9d7bff',
  '#3fb6c4',
  '#9aa4b2'
]

function chartRows(section, src) {
  const cfg = section.chart || {}
  let raw = pick(src.data, section.path)
  if (raw && !Array.isArray(raw) && typeof raw === 'object') {
    raw = Object.entries(raw).map(([k, v]) => ({ label: k, value: v }))
  }
  if (!Array.isArray(raw)) return null
  const xKey = cfg.x || 'label'
  const yKey = cfg.y || 'value'
  return raw
    .map(r => ({ label: String(pick(r, xKey) ?? ''), value: Number(pick(r, yKey)) }))
    .filter(r => r.label !== '' && Number.isFinite(r.value))
}

function BarChart({ rows, unit, height }) {
  const H = Math.max(140, height || 200)
  const W = 640
  const padTop = 20
  const padBottom = 30
  const padX = 6
  const max = Math.max(...rows.map(r => r.value), 0) || 1
  const innerW = W - padX * 2
  const innerH = H - padTop - padBottom
  const baseY = padTop + innerH
  const slot = innerW / rows.length
  const bw = Math.min(46, Math.max(8, slot * 0.56))
  const accent = CHART_PALETTE[0]
  const labelEvery = rows.length > 10 ? Math.ceil(rows.length / 10) : 1
  return jsx('svg', {
    viewBox: `0 0 ${W} ${H}`,
    role: 'img',
    style: { width: '100%', maxHeight: H, height: 'auto', display: 'block' },
    children: [
      ...[0.25, 0.5, 0.75, 1].map((f, i) =>
        jsx('line', {
          x1: padX, x2: W - padX, y1: baseY - innerH * f, y2: baseY - innerH * f,
          stroke: C.stroke, strokeWidth: 1, strokeDasharray: f === 1 ? undefined : '3 4', opacity: f === 1 ? 1 : 0.55
        }, `grid-${i}`)
      ),
      ...rows.map((r, i) => {
        const h = Math.max(2, (Math.max(r.value, 0) / max) * innerH)
        const x = padX + slot * i + (slot - bw) / 2
        const y = baseY - h
        return jsxs('g', {
          key: `bar-${i}`,
          children: [
            jsx('title', { children: `${r.label}: ${r.value}${unit || ''}` }),
            jsx('rect', { x, y, width: bw, height: h, rx: 3, fill: accent, opacity: 0.88 }),
            jsx('text', { x: x + bw / 2, y: y - 6, textAnchor: 'middle', fontSize: 10.5, fill: C.secondary, children: `${r.value}${unit || ''}` }),
            i % labelEvery === 0 ? jsx('text', { x: x + bw / 2, y: baseY + 17, textAnchor: 'middle', fontSize: 10.5, fill: C.tertiary, children: shorten(r.label, 12) }, `lab-${i}`) : null
          ]
        })
      })
    ]
  })
}

function LineChart({ rows, unit, height }) {
  const H = Math.max(140, height || 200)
  const W = 640
  const padTop = 20
  const padBottom = 30
  const padX = 10
  const max = Math.max(...rows.map(r => r.value), 0) || 1
  const innerW = W - padX * 2
  const innerH = H - padTop - padBottom
  const baseY = padTop + innerH
  const stepX = rows.length > 1 ? innerW / (rows.length - 1) : 0
  const pts = rows.map((r, i) => ({
    x: rows.length > 1 ? padX + stepX * i : padX + innerW / 2,
    y: baseY - (Math.max(r.value, 0) / max) * innerH,
    ...r
  }))
  const line = pts.map(pt => `${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(' ')
  const area = `${padX + innerW},${baseY} ${line} ${pts[0].x.toFixed(1)},${baseY}`
  const accent = CHART_PALETTE[0]
  const labelEvery = rows.length > 8 ? Math.ceil(rows.length / 8) : 1
  return jsx('svg', {
    viewBox: `0 0 ${W} ${H}`,
    role: 'img',
    style: { width: '100%', maxHeight: H, height: 'auto', display: 'block' },
    children: [
      ...[0.5, 1].map((f, i) =>
        jsx('line', {
          x1: padX, x2: W - padX, y1: baseY - innerH * f, y2: baseY - innerH * f,
          stroke: C.stroke, strokeWidth: 1, strokeDasharray: f === 1 ? undefined : '3 4', opacity: f === 1 ? 1 : 0.55
        }, `grid-${i}`)
      ),
      jsx('polygon', { points: area, fill: accent, opacity: 0.12 }),
      jsx('polyline', { points: line, fill: 'none', stroke: accent, strokeWidth: 2, strokeLinejoin: 'round', strokeLinecap: 'round' }),
      ...pts.map((pt, i) =>
        jsxs('g', {
          key: `pt-${i}`,
          children: [
            jsx('title', { children: `${pt.label}: ${pt.value}${unit || ''}` }),
            jsx('circle', { cx: pt.x, cy: pt.y, r: 3.2, fill: accent, stroke: 'var(--ui-surface, var(--background, #fff))', strokeWidth: 1.5 }),
            i % labelEvery === 0 ? jsx('text', { x: pt.x, y: baseY + 17, textAnchor: 'middle', fontSize: 10.5, fill: C.tertiary, children: shorten(pt.label, 10) }, `lab-${i}`) : null
          ]
        })
      )
    ]
  })
}

function DonutChart({ rows, unit, colors }) {
  const palette = Array.isArray(colors) && colors.length ? colors : CHART_PALETTE
  const positive = rows.filter(r => r.value > 0)
  const total = positive.reduce((sum, r) => sum + r.value, 0) || 1
  const radius = 60
  const circ = 2 * Math.PI * radius
  let offset = 0
  const segments = positive.map((r, i) => {
    const frac = r.value / total
    const len = Math.max(0, frac * circ - 1.5)
    const seg = { ...r, frac, len, offset, color: palette[i % palette.length] }
    offset += frac * circ
    return seg
  })
  return jsxs('div', {
    style: { display: 'flex', alignItems: 'center', gap: 20, flexWrap: 'wrap' },
    children: [
      jsx('svg', {
        viewBox: '0 0 160 160',
        role: 'img',
        style: { width: 160, height: 160, flex: '0 0 auto', transform: 'rotate(-90deg)' },
        children: positive.length === 0
          ? jsx('circle', { cx: 80, cy: 80, r: radius, fill: 'none', stroke: C.stroke, strokeWidth: 18 })
          : segments.map((sg, i) =>
              jsx('circle', {
                cx: 80, cy: 80, r: radius, fill: 'none', stroke: sg.color, strokeWidth: 18,
                strokeDasharray: `${sg.len.toFixed(2)} ${(circ - sg.len).toFixed(2)}`,
                strokeDashoffset: (-sg.offset).toFixed(2),
                children: jsx('title', { children: `${sg.label}: ${sg.value}${unit || ''}` })
              }, `seg-${i}`)
            )
      }),
      jsx('div', {
        style: { display: 'flex', flexDirection: 'column', gap: 5, flex: '1 1 160px', minWidth: 140 },
        children: segments.map((sg, i) =>
          jsxs('div', {
            key: `leg-${i}`,
            style: { display: 'flex', alignItems: 'center', gap: 7, fontSize: 12, color: C.secondary },
            children: [
              jsx('span', { style: { width: 9, height: 9, borderRadius: 3, background: sg.color, flex: '0 0 auto' } }),
              jsx('span', { style: { flex: '1 1 auto', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: C.primary }, children: sg.label }),
              jsx('span', { style: { fontVariantNumeric: 'tabular-nums', color: C.tertiary }, children: `${sg.value}${unit || ''} · ${Math.round(sg.frac * 100)}%` })
            ]
          }, `leg-${i}`)
        )
      })
    ]
  })
}

function ChartSection({ section, src }) {
  if (!src) return emptyNote('No source configured.')
  if (!src.ok) return errorNote(src.error || 'source failed')
  const rows = chartRows(section, src)
  if (rows === null) return emptyNote('Source returned no chart rows at the configured path.')
  if (rows.length === 0) return emptyNote(section.empty || 'No chart data.')
  const cfg = section.chart || {}
  const kind = String(cfg.kind || 'bar').toLowerCase()
  const unit = cfg.unit || ''
  const chart =
    kind === 'donut'
      ? jsx(DonutChart, { rows, unit, colors: cfg.colors })
      : kind === 'line'
        ? jsx(LineChart, { rows, unit, height: Number(cfg.height) || 200 })
        : jsx(BarChart, { rows, unit, height: Number(cfg.height) || 200 })
  return jsx('div', { style: { flex: '1 1 auto', minHeight: 0, display: 'flex', alignItems: 'center', width: '100%' }, children: chart })
}

function SectionBody({ section, src, openExternal, onOpenDetail, onOpenTab, capped = true }) {
  const type = String(section.type || 'markdown').toLowerCase()
  if (type === 'probes') return jsx(Probes, { src })
  if (type === 'list') return jsx(ListSection, { section, src, openExternal, onOpenDetail, onOpenTab, capped })
  if (type === 'cards') return jsx(CardsSection, { section, src, openExternal, onOpenDetail, capped })
  if (type === 'table') return jsx(TableSection, { section, src, capped })
  if (type === 'links') return jsx(LinksSection, { section, src, openExternal, capped })
  if (type === 'chart') return jsx(ChartSection, { section, src })
  return jsx(MarkdownSection, { section, src, openExternal, capped })
}

function DetailModal({ rest, api, boardId, detail, onClose, openExternal }) {
  const agent = useAgentProfile()
  const call = api || ((path, opts) => rest(withAgent(path, agent), opts))
  const detailParams = detail ? detail.params || (detail.param || detail.value !== undefined ? { [detail.param || 'id']: detail.value } : {}) : {}
  const detailQs = Object.entries(detailParams)
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`)
    .join('&')
  const q = useQuery({
    queryKey: ['boards', 'source', boardId, detail && detail.source, detailQs, agent || ''],
    queryFn: () => call(`/source?board=${encodeURIComponent(boardId)}&name=${encodeURIComponent(detail.source)}${detailQs ? `&${detailQs}` : ''}`),
    enabled: Boolean(detail),
    staleTime: 30000,
    retry: 1
  })
  const res = q.data
  const payload = res && res.data
  const ok = Boolean(res && res.ok)
  let text = ''
  if (ok) {
    if (typeof payload === 'string') text = payload
    else if (payload && typeof payload.text === 'string') text = payload.text
    else if (payload) text = JSON.stringify(payload, null, 2)
  }
  const links = payload && Array.isArray(payload.links) ? payload.links : []
  const attachments = payload && Array.isArray(payload.attachments) ? payload.attachments : []
  const loading = q.isLoading && !res

  return jsxs(Dialog, {
    open: Boolean(detail),
    onOpenChange: open => {
      if (!open) onClose()
    },
    children: jsxs(DialogContent, {
      style: { width: 'min(780px, 94vw)', maxWidth: 'none' },
      children: [
        jsx(DialogHeader, {
          children: jsxs('div', { style: { minWidth: 0 }, children: [
            jsx(DialogTitle, { children: (detail && detail.title) || 'Details' }),
            ok && payload && (payload.from || payload.subtitle || payload.date)
              ? jsx(DialogDescription, {
                  children: [payload.from || payload.subtitle, payload.date ? fmtWhen(payload.date) : ''].filter(Boolean).join(' · ')
                })
              : null
          ] })
        }),
        loading
          ? jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 8 }, children: [
              jsx(Skeleton, { style: { height: 14, width: '60%' } }),
              jsx(Skeleton, { style: { height: 14, width: '90%' } })
            ] })
          : !ok
            ? jsx('div', { style: { fontSize: 12, color: C.danger }, children: (res && res.error) || (q.error && q.error.message) || 'Could not load details' })
            : jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 10 }, children: [
                jsx('div', {
                  style: {
                    overflowY: 'auto',
                    maxHeight: 'min(58vh, 560px)',
                    border: `1px solid ${C.stroke}`,
                    borderRadius: 10,
                    padding: '14px 16px',
                    background: 'color-mix(in srgb, var(--foreground, currentColor) 2.5%, transparent)'
                  },
                  children:
                    detail && detail.render === 'markdown'
                      ? jsx(Markdown, { text: text || '', openExternal })
                      : jsx('div', { style: { whiteSpace: 'pre-wrap', fontSize: 13.5, lineHeight: 1.6, color: C.primary }, children: text || '(empty)' })
                }),
                links.length > 0
                  ? jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 }, children: [
                      jsx('div', { style: { fontSize: 11, color: C.tertiary, textTransform: 'uppercase', letterSpacing: '0.04em' }, children: 'Links' }),
                      ...links.slice(0, 8).map((l, i) => {
                        const href = typeof l === 'string' ? l : (l && (l.url || '')) || ''
                        const label = typeof l === 'string' ? shorten(l, 90) : (l && (l.label || l.url)) || href
                        if (!href) return null
                        return jsx('div', {
                          key: `dl-${i}`,
                          role: 'link',
                          tabIndex: 0,
                          title: href,
                          onClick: () => openExternal(href),
                          onKeyDown: e => {
                            if (e.key === 'Enter') openExternal(href)
                          },
                          style: { fontSize: 12, color: C.accent, cursor: 'pointer', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', textDecoration: 'underline', textUnderlineOffset: 2 },
                          children: label
                        })
                      })
                    ] })
                  : null,
                attachments.length > 0
                  ? jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 }, children: [
                      jsx('div', { style: { fontSize: 11, color: C.tertiary, textTransform: 'uppercase', letterSpacing: '0.04em' }, children: 'Attachments' }),
                      ...attachments.map((a, i) => jsx('div', { key: `at-${i}`, style: { fontSize: 12, color: C.secondary }, children: a.filename || a.name || 'attachment' }))
                    ] })
                  : null
              ] }),
        jsxs('div', { style: { display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 4 }, children: [
          jsx(Button, { variant: 'secondary', size: 'xs', type: 'button', onClick: onClose, children: 'Close' })
        ] })
      ]
    })
  })
}

// ── Tabbed boards: `tabs` + `feed` sections (clickable items with context) ──
const FEED_TONES = { danger: C.danger, warn: C.warn, good: 'var(--ds-success, #2f9e62)', muted: C.tertiary }
const DONE_KEY = 'boards.done'

function readDone() {
  try {
    return JSON.parse(localStorage.getItem(DONE_KEY)) || {}
  } catch (err) {
    return {}
  }
}

const clamp = lines => ({ overflow: 'hidden', display: '-webkit-box', WebkitLineClamp: lines, WebkitBoxOrient: 'vertical', overflowWrap: 'anywhere' })
const chip = color => ({ fontSize: 10.5, fontWeight: 600, color, background: `color-mix(in srgb, ${color} 12%, transparent)`, borderRadius: 999, padding: '1px 8px', whiteSpace: 'nowrap' })

function FeedItem({ it, done, onOpen }) {
  const [hover, setHover] = useState(false)
  const color = FEED_TONES[it.tone] || C.tertiary
  return jsxs('button', {
    type: 'button',
    onClick: onOpen,
    onMouseEnter: () => setHover(true),
    onMouseLeave: () => setHover(false),
    style: { display: 'flex', alignItems: 'center', gap: 14, width: '100%', textAlign: 'left', cursor: 'pointer', font: 'inherit', padding: '13px 14px', borderRadius: 10, border: `1px solid ${hover ? C.accent : C.stroke}`, background: hover ? C.hoverBg : C.softBg, opacity: done ? 0.5 : 1 },
    children: [
      jsx('span', { key: 'dot', style: { width: 8, height: 8, borderRadius: 99, background: color, flex: '0 0 auto' } }),
      jsxs('span', { key: 'text', style: { flex: '1 1 auto', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 4 }, children: [
        jsx('span', { key: 't', style: { fontSize: 13.5, fontWeight: 560, color: C.primary, lineHeight: 1.4, ...clamp(2) }, children: it.title }),
        it.tag || it.detail
          ? jsxs('span', { key: 'd', style: { display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }, children: [
              it.tag ? jsx('span', { key: 'g', style: chip(color), children: it.tag }) : null,
              jsx('span', { key: 'x', style: { fontSize: 12, color: C.tertiary, minWidth: 0, ...clamp(1) }, children: it.detail })
            ] })
          : null
      ] }),
      it.metric
        ? jsxs('span', { key: 'm', style: { flex: '0 0 auto', textAlign: 'right', display: 'flex', flexDirection: 'column' }, children: [
            jsx('span', { key: 'v', style: { fontSize: 18, fontWeight: 650, color: it.tone === 'muted' ? C.primary : color, fontVariantNumeric: 'tabular-nums' }, children: it.metric }),
            jsx('span', { key: 'u', style: { fontSize: 10.5, color: C.tertiary }, children: it.unit })
          ] })
        : null,
      jsx(Codicon, { key: 'c', name: 'chevron-right', size: 14, style: { color: hover ? C.accent : C.tertiary, flex: '0 0 auto' } })
    ]
  })
}

function FeedSection({ section, src, done, onSelect, capped = true }) {
  const [showDone, setShowDone] = useState(false)
  if (!src) return emptyNote('No source configured.')
  if (!src.ok) return errorNote(src.error || 'source failed')
  const rows = pick(src.data, section.path)
  if (!Array.isArray(rows) || rows.length === 0) return emptyNote(section.empty || 'Nothing to show.')
  const isDone = it => it.dismissable && done[it.key]
  const hidden = rows.filter(isDone).length
  return jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 8, ...capProps(section, 'list', capped) }, children: [
    ...rows.filter(it => showDone || !isDone(it)).map(it => jsx(FeedItem, { it, done: isDone(it), onOpen: () => onSelect(it) }, it.key)),
    hidden
      ? jsx('button', { key: 'more', type: 'button', onClick: () => setShowDone(!showDone), style: { alignSelf: 'flex-start', background: 'none', border: 'none', padding: 0, cursor: 'pointer', font: 'inherit', fontSize: 12, color: C.tertiary }, children: showDone ? 'Hide done' : `Show ${hidden} done` })
      : null
  ] })
}

function ItemDialog({ it, done, profile, onToggleDone, onClose, openExternal }) {
  const [note, setNote] = useState('')
  useEffect(() => setNote(''), [it && it.key])
  if (!it) return null
  const copy = async prompt => {
    try {
      await navigator.clipboard.writeText(prompt)
      setNote('Prompt copied. Paste it into a new chat.')
    } catch (err) {
      setNote(prompt)
    }
  }
  // Puts the prompt in a new chat's composer; the user reviews it and presses Enter.
  const ask = async prompt => {
    haptic('tap')
    try {
      if (!host.newChat || !host.composer) return copy(prompt)
      onClose()
      await host.newChat(profile || currentAgent() || null)
      const placed = await host.composer.setDraft('new', prompt)
      if (!placed) await navigator.clipboard.writeText(prompt)
    } catch (err) {
      return copy(prompt)
    }
  }
  return jsx(Dialog, {
    open: true,
    onOpenChange: open => {
      if (!open) onClose()
    },
    children: jsxs(DialogContent, {
      style: { width: 'min(680px, 94vw)', maxWidth: 'none' },
      children: [
        jsx(DialogHeader, { key: 'h', children: jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 8, alignItems: 'flex-start', minWidth: 0 }, children: [
          it.tag ? jsx('span', { key: 'g', style: chip(FEED_TONES[it.tone] || C.tertiary), children: it.tag }) : null,
          jsx(DialogTitle, { key: 't', style: { lineHeight: 1.4, overflowWrap: 'anywhere' }, children: it.title }),
          it.detail ? jsx(DialogDescription, { key: 'd', children: it.detail }) : null
        ] }) }),
        jsxs('div', { key: 'b', style: { overflowY: 'auto', maxHeight: 'min(50vh, 460px)', display: 'flex', flexDirection: 'column', gap: 14 }, children: [
          it.facts && it.facts.length
            ? jsx('div', { key: 'f', style: { display: 'grid', gridTemplateColumns: 'max-content 1fr', columnGap: 18, rowGap: 6, fontSize: 12.5 }, children: it.facts.flatMap(([k, v]) => [
                jsx('span', { style: { color: C.tertiary }, children: k }, `k-${k}`),
                jsx('span', { style: { color: C.primary, overflowWrap: 'anywhere' }, children: v }, `v-${k}`)
              ]) })
            : null,
          it.body ? jsx(Markdown, { key: 'm', text: it.body, openExternal }) : null
        ] }),
        jsxs('div', { key: 'a', style: { display: 'flex', flexWrap: 'wrap', gap: 8, borderTop: `1px solid ${C.stroke}`, paddingTop: 14 }, children: [
          ...(it.actions || []).map((a, i) => jsx(Button, { variant: i === 0 ? 'default' : 'secondary', size: 'sm', type: 'button', title: a.prompt, onClick: () => ask(a.prompt), children: a.label }, `a-${i}`)),
          ...(it.links || []).map((l, i) => jsx(Button, { variant: 'secondary', size: 'sm', type: 'button', onClick: () => openExternal(l.url), children: `${l.label} ↗` }, `l-${i}`)),
          it.dismissable ? jsx(Button, { key: 'done', variant: 'ghost', size: 'sm', type: 'button', style: { marginLeft: 'auto' }, onClick: () => { onToggleDone(it.key); onClose() }, children: done[it.key] ? 'Mark not done' : 'Mark done' }) : null
        ] }),
        jsx('div', { key: 'n', style: { fontSize: 11.5, color: C.tertiary, overflowWrap: 'anywhere' }, children: note || ((it.actions || []).length ? 'Buttons open a new chat with the request written for you. Nothing is sent until you press Enter.' : '') })
      ]
    })
  })
}

function TabbedBody({ board, sources, openExternal, tab, setTab, rest, boardId }) {
  const [selected, setSelected] = useState(null)
  const [detail, setDetail] = useState(null)
  const [done, setDone] = useState(readDone)
  const [collapsedSections, setCollapsedSections] = useState(readCollapsedSections)
  const toggleSection = (key, collapsedNow) => {
    const next = { ...readCollapsedSections() }
    next[key] = !collapsedNow
    setCollapsedSections(next)
    try {
      localStorage.setItem(COLLAPSED_SECTIONS_KEY, JSON.stringify(next))
    } catch (err) {}
  }
  const toggleDone = key => {
    const next = { ...done }
    if (next[key]) delete next[key]
    else next[key] = Date.now()
    setDone(next)
    try {
      localStorage.setItem(DONE_KEY, JSON.stringify(next))
    } catch (err) {}
  }
  const count = t => {
    const src = sources[t.source]
    if (!src || !src.ok) return null
    // "today" is a to-do count, so finished items leave it.
    const rows = t.id === 'today' ? pick(src.data, 'attention') : null
    if (Array.isArray(rows)) return rows.filter(it => !(it.dismissable && done[it.key])).length
    // A tab without countPath has no chip: never fall through to pick(data, undefined),
    // which returns the whole source object and crashes React as an invalid child.
    if (!t.countPath) return null
    const n = pick(src.data, t.countPath)
    return typeof n === 'number' || (typeof n === 'string' && n !== '') ? n : null
  }
  const sections = (board.sections || []).filter(s => s.tab === tab)
  return jsxs('div', { style: { width: '100%' }, children: [
    jsx('div', { key: 'tabs', role: 'tablist', style: { display: 'flex', gap: 4, borderBottom: `1px solid ${C.stroke}`, margin: '8px 0 24px', overflowX: 'auto' }, children: board.tabs.map(t => {
      const n = count(t)
      const active = t.id === tab
      return jsxs('button', {
        type: 'button', role: 'tab', 'aria-selected': active, onClick: () => setTab(t.id),
        style: { display: 'flex', alignItems: 'center', gap: 7, background: 'none', border: 'none', borderBottom: `2px solid ${active ? C.accent : 'transparent'}`, padding: '8px 14px 10px', cursor: 'pointer', font: 'inherit', fontSize: 13.5, fontWeight: active ? 620 : 500, color: active ? C.primary : C.secondary, whiteSpace: 'nowrap' },
        children: [t.label, n ? jsx('span', { key: 'n', style: chip(active ? C.accent : C.tertiary), children: n }) : null]
      }, t.id)
    }) }),
    jsx('div', { key: 'grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(440px, 100%), 1fr))', columnGap: 28, rowGap: 36, alignItems: 'start' }, children: sections.map((section, si) => {
      const src = sources[section.source]
      const sub = section.subtitlePath && src && src.ok ? display(pick(src.data, section.subtitlePath)) : section.subtitle || ''
      const collapsible = Boolean(section.collapsible)
      const secKey = sectionCollapseKey(boardId, tab, section, si)
      const collapsed = collapsible && (Object.prototype.hasOwnProperty.call(collapsedSections, secKey) ? Boolean(collapsedSections[secKey]) : Boolean(section.collapsed))
      const toggle = collapsible ? () => toggleSection(secKey, collapsed) : undefined
      return jsxs('section', { style: { minWidth: 0, gridColumn: section.wide ? '1 / -1' : undefined }, children: [
        jsxs('div', {
          key: 'hd',
          role: collapsible ? 'button' : undefined,
          tabIndex: collapsible ? 0 : undefined,
          'aria-expanded': collapsible ? !collapsed : undefined,
          onClick: toggle,
          onKeyDown: collapsible && toggle ? e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle() } } : undefined,
          style: { display: 'flex', flexDirection: 'column', minHeight: collapsible && collapsed ? 28 : 42, cursor: collapsible ? 'pointer' : undefined, userSelect: collapsible ? 'none' : undefined },
          children: [
            jsxs('div', { key: 'hr', style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }, children: [
              collapsible ? jsx('span', { key: 'ch', 'aria-hidden': 'true', style: { fontSize: 11, color: C.tertiary, width: 11, flex: '0 0 auto', lineHeight: '20px' }, children: collapsed ? '▸' : '▾' }) : null,
              jsx('div', { key: 'h', style: { flex: '1 1 auto', minWidth: 0, fontSize: 15, fontWeight: 640, color: C.primary, lineHeight: '20px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, children: section.title })
            ] }),
            jsx('div', { key: 's', style: { fontSize: 12, color: C.tertiary, marginTop: 2, lineHeight: '16px', minHeight: 16, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', paddingLeft: collapsible ? 17 : 0 }, children: sub })
          ]
        }),
        collapsed
          ? null
          : jsx('div', { key: 'b', style: { marginTop: 12 }, children: section.type === 'feed'
              ? jsx(FeedSection, { section, src, done, onSelect: setSelected, capped: false })
              : jsx(SectionBody, { section, src, openExternal, onOpenDetail: setDetail, onOpenTab: setTab, capped: false }) })
      ] }, `${tab}-${section.title || si}`)
    }) }),
    jsx(ItemDialog, { key: 'dlg', it: selected, done, profile: board.agentProfile, onToggleDone: toggleDone, onClose: () => setSelected(null), openExternal }),
    jsx(DetailModal, { key: 'detail', rest, boardId, detail, onClose: () => setDetail(null), openExternal })
  ] })
}

function BoardPage({ rest, openExternal, boardId, target }) {
  const agent = useAgentProfile()
  const api = targetApi(target, rest, agent)
  const queryKeyAgent = target ? `${target.connectionId || ''}:${target.routeProfile || ''}` : agent || ''
  const query = useQuery({
    queryKey: ['boards', 'run', boardId, queryKeyAgent],
    queryFn: () => api(`/run?board=${encodeURIComponent(boardId)}`),
    refetchInterval: q => {
      const sec = q?.state?.data?.board?.refreshSeconds
      return (Number(sec) || 60) * 1000
    },
    staleTime: 20000,
    retry: 1
  })

  const data = query.data
  const loading = query.isLoading && !data
  const ok = Boolean(data && data.ok)
  const board = (data && data.board) || {}
  const sources = (data && data.sources) || {}
  const stats = board.stats || []
  const sections = board.sections || []
  const refresh = () => {
    haptic('tap')
    query.refetch()
  }

  const [tab, setTab] = useState(null)
  const [collapsedSections, setCollapsedSections] = useState(readCollapsedSections)
  const toggleSection = (key, collapsedNow) => {
    const next = { ...readCollapsedSections() }
    next[key] = !collapsedNow
    setCollapsedSections(next)
    try {
      localStorage.setItem(COLLAPSED_SECTIONS_KEY, JSON.stringify(next))
    } catch (err) {}
  }
  const tabbed = ok && Array.isArray(board.tabs) && board.tabs.length > 0
  const activeTab = tabbed ? tab || board.tabs[0].id : null
  const [detail, setDetail] = useState(null)
  const [editing, setEditing] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)

  const header = jsxs('div', {
    style: { display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 16 },
    children: [
      jsx('div', {
        style: {
          width: 36,
          height: 36,
          borderRadius: 9,
          display: 'grid',
          placeItems: 'center',
          background: C.softBg,
          border: `1px solid ${C.stroke}`,
          color: C.accent
        },
        children: jsx(Codicon, { name: board.icon || 'dashboard', size: 19 })
      }),
      jsxs('div', {
        style: { flex: '1 1 220px', minWidth: 200 },
        children: [
          jsx('div', { style: { fontSize: 20, fontWeight: 650, color: C.primary, lineHeight: 1.2, letterSpacing: '-0.01em' }, children: board.title || boardId }),
          jsx('div', {
            style: { fontSize: 12.5, color: C.tertiary, marginTop: 3 },
            children: ok
              ? `${board.description ? `${board.description} · ` : ''}updated ${fmtAge((Date.now() - (data.generatedAt || 0) * 1000) / 1000)}`
              : board.description || `Board: ${boardId}`
          })
        ]
      }),
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 8 },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: C.secondary },
            children: [
              jsx(StatusDot, { key: 'd', tone: ok ? 'good' : loading ? 'muted' : 'warn' }),
              ok ? 'live' : loading ? 'loading…' : 'error'
            ]
          }),
          jsx(Button, {
            variant: 'secondary',
            size: 'xs',
            type: 'button',
            onClick: () => setEditing(true),
            children: jsxs('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 4 }, children: [
              jsx(Codicon, { key: 'ic', name: 'edit', size: 12 }),
              'Edit'
            ] })
          }),
          jsx(Button, {
            variant: 'secondary',
            size: 'xs',
            type: 'button',
            onClick: () => setConfirmDelete(true),
            children: jsxs('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 4 }, children: [
              jsx(Codicon, { key: 'ic', name: 'trash', size: 12 }),
              'Delete'
            ] })
          }),
          jsx(Button, {
            variant: 'secondary',
            size: 'xs',
            type: 'button',
            onClick: refresh,
            disabled: query.isFetching,
            children: jsxs('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 4 }, children: [
              jsx(Codicon, { key: 'ic', name: 'refresh', size: 12, spinning: query.isFetching }),
              query.isFetching ? 'Refreshing' : 'Refresh'
            ] })
          })
        ]
      })
    ]
  })

  if (loading) {
    return jsxs('div', { style: { height: '100%', overflowY: 'auto', padding: '24px 28px 40px' }, children: [
      header,
      jsxs('div', { style: { display: 'flex', gap: 12, flexWrap: 'wrap', marginBottom: 14 }, children: [
        jsx(Skeleton, { style: { flex: '1 1 160px', height: 84, borderRadius: 10 } }),
        jsx(Skeleton, { style: { flex: '1 1 160px', height: 84, borderRadius: 10 } }),
        jsx(Skeleton, { style: { flex: '1 1 160px', height: 84, borderRadius: 10 } })
      ] }),
      jsxs('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(360px, 1fr))', gap: 14 }, children: [
        jsx(Skeleton, { style: { height: 220, borderRadius: 10 } }),
        jsx(Skeleton, { style: { height: 220, borderRadius: 10 } })
      ] })
    ] })
  }

  return jsxs('div', { style: { height: '100%', overflowY: 'auto', padding: '24px 28px 40px' }, children: [
    header,
    !ok
      ? jsxs('div', {
          style: { ...cardStyle, borderColor: 'color-mix(in srgb, var(--destructive, #d9534f) 45%, transparent)', display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 },
          children: [
            jsx(Codicon, { key: 'ic', name: 'warning', size: 16, style: { color: C.danger } }),
            jsxs('div', { key: 'm', style: { flex: '1 1 auto', fontSize: 13, color: C.primary }, children: [
              jsx('div', { style: { fontWeight: 600 }, children: 'Could not load this board' }),
              jsx('div', { style: { fontSize: 12, color: C.secondary }, children: (data && data.error) || (query.error && query.error.message) || 'Unknown error' })
            ] }),
            jsx(Button, { key: 'r', variant: 'secondary', size: 'xs', type: 'button', onClick: refresh, children: 'Retry' })
          ]
        })
      : null,
    ok && stats.length > 0
      ? jsx('div', {
          style: {
            display: 'grid',
            gridTemplateColumns: tabbed ? 'repeat(auto-fit, minmax(150px, 1fr))' : 'repeat(auto-fit, minmax(165px, 1fr))',
            gap: 12,
            marginBottom: 16,
            alignItems: 'stretch'
          },
          children: stats.map((s, i) => {
            const src = s.source ? sources[s.source] : null
            const value = s.value !== undefined ? s.value : src && src.ok ? pick(src.data, s.path) : undefined
            let hint = s.hint || ''
            if (!hint && s.hintSource && sources[s.hintSource]) {
              const hs = sources[s.hintSource]
              hint = hs.ok ? display(pick(hs.data, s.hintPath)) : hs.error || ''
            }
            if (!hint && src && src.ok === false) hint = src.error || ''
            let tone = s.tone || 'default'
            if (s.tonePath && src && src.ok) tone = pick(src.data, s.tonePath) || tone
            else if (s.toneSource && sources[s.toneSource]) {
              const ts = sources[s.toneSource]
              if (ts.ok) tone = pick(ts.data, s.tonePath) || tone
            }
            return jsx(Stat, { label: s.label || `stat ${i + 1}`, value: display(value), hint, tone, onClick: tabbed && s.tab ? () => setTab(s.tab) : undefined }, `stat-${i}`)
          })
        })
      : null,
    tabbed
      ? jsx(TabbedBody, { board, sources, openExternal, tab: activeTab, setTab, rest, boardId })
      : ok && sections.length > 0
      ? jsx('div', {
          style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 400px), 1fr))', gap: 16, alignItems: 'stretch' },
          children: sections.map((section, i) => {
            const src = section.source ? sources[section.source] : null
            const wide = section.wide === true || String(section.type || '').toLowerCase() === 'table'
            const collapsible = Boolean(section.collapsible)
            const secKey = sectionCollapseKey(boardId, activeTab || '', section, i)
            const collapsed = collapsible && (Object.prototype.hasOwnProperty.call(collapsedSections, secKey) ? Boolean(collapsedSections[secKey]) : Boolean(section.collapsed))
            return jsx(
              'div',
              { style: { ...(wide ? { gridColumn: '1 / -1' } : {}), minWidth: 0, ...(collapsed ? { alignSelf: 'start' } : {}) }, children: jsx(Card, {
                title: section.title || section.source || `Section ${i + 1}`,
                subtitle: section.subtitlePath && section.source && sources[section.source] && sources[section.source].ok
                  ? display(pick(sources[section.source].data, section.subtitlePath))
                  : section.subtitle || undefined,
                icon: section.icon || undefined,
                right: section.source && sources[section.source] ? jsx(Badge, { size: 'xs', variant: 'outline', children: `${sources[section.source].ms || 0} ms` }) : null,
                collapsible,
                collapsed,
                onToggle: collapsible ? () => toggleSection(secKey, collapsed) : undefined,
                children: jsx(SectionBody, { section, src, openExternal, onOpenDetail: setDetail })
              }) },
              `sec-${i}`
            )
          })
        })
      : ok
        ? jsx('div', { style: { ...cardStyle, fontSize: 13, color: C.secondary }, children: 'This board has no sections yet — add some to its JSON file.' })
        : null,
    tabbed ? null : jsx('div', {
      style: { marginTop: 16, fontSize: 11, color: C.tertiary },
      children: `Board definition: <hermes home>/boards/${boardId}.json · refreshes every ${board.refreshSeconds || 60} s while open`
    }),
    jsx(DetailModal, { rest, api, boardId, detail, onClose: () => setDetail(null), openExternal }),
    editing
      ? jsx(BoardEditor, {
          rest,
          api,
          mode: 'edit',
          boardId,
          onClose: () => setEditing(false),
          onSaved: () => query.refetch()
        })
      : null,
    confirmDelete
      ? jsx(DeleteBoardDialog, {
          rest,
          api,
          boardId,
          title: board.title || boardId,
          onClose: () => setConfirmDelete(false),
          onDeleted: () => {
            setConfirmDelete(false)
            refreshBoardNav()
            host.navigate('/boards')
          }
        })
      : null
  ] })
}

const NEW_BOARD_TEMPLATE = `{
  "id": "my-board",
  "title": "My Board",
  "description": "",
  "icon": "dashboard",
  "order": 100,
  "refreshSeconds": 60,
  "sources": {
    "status": {"type": "probe", "items": [{"name": "Example", "url": "https://example.com"}]}
  },
  "stats": [],
  "sections": [
    {"title": "Status", "type": "probes", "source": "status", "wide": true}
  ]
}`

const fieldStyle = {
  width: '100%',
  boxSizing: 'border-box',
  border: `1px solid ${C.stroke}`,
  borderRadius: 8,
  padding: '8px 10px',
  fontSize: 12,
  color: C.primary,
  background: 'transparent',
  outline: 'none'
}

function BoardEditor({ rest, api, mode, boardId, onClose, onSaved }) {
  const call = api || ((path, opts) => rest(path, opts))
  const isNew = mode === 'create'
  const q = useQuery({
    queryKey: ['boards', 'file', boardId],
    queryFn: () => call(`/board?id=${encodeURIComponent(boardId)}`),
    enabled: !isNew && Boolean(boardId),
    staleTime: 0,
    retry: 1
  })
  const [text, setText] = useState(isNew ? NEW_BOARD_TEMPLATE : '')
  const [idVal, setIdVal] = useState(isNew ? '' : boardId || '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(null)

  useEffect(() => {
    if (!isNew && q.data && q.data.ok) {
      setText(q.data.text || '')
      setIdVal(q.data.id || boardId)
    }
  }, [isNew, q.data, boardId])

  const save = async () => {
    setError('')
    const id = String((isNew ? idVal : boardId || idVal) || '').trim()
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(id)) {
      setError('Board id must start with a letter or digit and use only letters, digits, dot, dash or underscore.')
      return
    }
    setSaving(true)
    try {
      const res = await call('/board', { method: 'POST', body: { id, text } })
      if (res && res.ok) {
        setSaved(res)
        haptic('tap')
        try {
          refreshBoardNav()
        } catch (err) {}
        if (onSaved) onSaved(res.id, res.created)
      } else {
        setError((res && res.error) || 'Save failed')
      }
    } catch (err) {
      setError((err && err.message) || String(err))
    } finally {
      setSaving(false)
    }
  }

  const loadingText = !isNew && q.isLoading && !text

  return jsxs(Dialog, {
    open: true,
    onOpenChange: open => {
      if (!open) onClose()
    },
    children: jsxs(DialogContent, {
      style: { width: 'min(860px, 94vw)', maxWidth: 'none' },
      children: [
        jsx(DialogHeader, {
          children: jsxs('div', { style: { minWidth: 0 }, children: [
            jsx(DialogTitle, { children: isNew ? 'New board' : `Edit ${boardId}` }),
            jsx(DialogDescription, {
              children: isNew
                ? 'A board is a JSON file in <hermes home>/boards/. Give it an id and edit the JSON.'
                : 'Edit the board JSON. Saving rewrites its file and refreshes the board.'
            })
          ] })
        }),
        loadingText
          ? jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 8 }, children: [
              jsx(Skeleton, { style: { height: 14, width: '50%' } }),
              jsx(Skeleton, { style: { height: 200, width: '100%' } })
            ] })
          : jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 8, minWidth: 0 }, children: [
              jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 8 }, children: [
                jsx('span', { style: { fontSize: 12, color: C.secondary, width: 42 }, children: 'Id' }),
                jsx('input', {
                  value: idVal,
                  disabled: !isNew || Boolean(saved),
                  placeholder: 'my-board',
                  spellCheck: false,
                  onChange: e => setIdVal(e.target.value),
                  style: { ...fieldStyle, flex: '1 1 auto', fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace' }
                })
              ] }),
              jsx('textarea', {
                value: text,
                disabled: Boolean(saved),
                spellCheck: false,
                wrap: 'off',
                onChange: e => setText(e.target.value),
                style: {
                  ...fieldStyle,
                  height: 'min(54vh, 520px)',
                  resize: 'vertical',
                  fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
                  lineHeight: 1.45,
                  whiteSpace: 'pre',
                  overflow: 'auto',
                  tabSize: 2
                }
              }),
              error
                ? jsx('div', { style: { fontSize: 12, color: C.danger, lineHeight: 1.45, whiteSpace: 'pre-wrap' }, children: error })
                : null,
              saved
                ? jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 }, children: [
                    jsx('div', { style: { fontSize: 12, color: C.primary }, children: saved.created ? `Board "${saved.id}" created.` : `Board "${saved.id}" saved.` }),
                    (saved.warnings || []).length > 0
                      ? jsxs('div', { style: { fontSize: 11, color: C.warn, lineHeight: 1.45 }, children: [
                          jsx('div', { children: 'Checks:' }),
                          ...saved.warnings.map((w, i) => jsx('div', { key: `w-${i}` }, `• ${w}`))
                        ] })
                      : null
                  ] })
                : null
            ] }),
        jsxs('div', { style: { display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 6 }, children: [
          saved
            ? jsx(Button, { variant: 'secondary', size: 'xs', type: 'button', onClick: onClose, children: 'Close' })
            : jsx(Button, { variant: 'secondary', size: 'xs', type: 'button', onClick: onClose, children: 'Cancel' }),
          saved
            ? null
            : jsx(Button, { variant: 'default', size: 'xs', type: 'button', onClick: save, disabled: saving || !text.trim(), children: saving ? 'Saving…' : isNew ? 'Create board' : 'Save' })
        ] })
      ]
    })
  })
}

function DeleteBoardDialog({ rest, api, boardId, title, onClose, onDeleted }) {
  const call = api || ((path, opts) => rest(path, opts))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const del = async () => {
    setBusy(true)
    setError('')
    try {
      const res = await call(`/board?id=${encodeURIComponent(boardId)}`, { method: 'DELETE' })
      if (res && res.ok) {
        haptic('tap')
        try {
          refreshBoardNav()
        } catch (err) {}
        if (onDeleted) onDeleted(boardId)
        else onClose()
      } else {
        setError((res && res.error) || 'Delete failed')
      }
    } catch (err) {
      setError((err && err.message) || String(err))
    } finally {
      setBusy(false)
    }
  }
  return jsxs(Dialog, {
    open: true,
    onOpenChange: open => {
      if (!open) onClose()
    },
    children: jsxs(DialogContent, {
      style: { width: 'min(460px, 92vw)', maxWidth: 'none' },
      children: [
        jsx(DialogHeader, {
          children: jsxs('div', { style: { minWidth: 0 }, children: [
            jsx(DialogTitle, { children: 'Delete board' }),
            jsx(DialogDescription, { children: `${title || boardId} (${boardId}) will be removed: its JSON file is deleted and the page goes away. This cannot be undone.` })
          ] })
        }),
        error ? jsx('div', { style: { fontSize: 12, color: C.danger }, children: error }) : null,
        jsxs('div', { style: { display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 6 }, children: [
          jsx(Button, { variant: 'secondary', size: 'xs', type: 'button', onClick: onClose, children: 'Cancel' }),
          jsx(Button, { variant: 'destructive', size: 'xs', type: 'button', onClick: del, disabled: busy, children: busy ? 'Deleting…' : 'Delete board' })
        ] })
      ]
    })
  })
}

function BoardsIndexPage({ rest, openExternal }) {
  const agent = useAgentProfile()
  const query = useQuery({
    queryKey: ['boards', 'all', agent || ''],
    queryFn: async () => ({ ok: true, groups: await collectAllBoards(rest) }),
    staleTime: 30000
  })
  const groups = (query.data && query.data.groups) || []
  const total = groups.reduce((n, g) => n + g.agents.reduce((m, a) => m + a.boards.length, 0), 0)
  const loading = query.isLoading && !query.data
  const [editor, setEditor] = useState(null)
  const [toDelete, setToDelete] = useState(null)

  const header = jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 18 }, children: [
    jsx('div', {
      style: { width: 36, height: 36, borderRadius: 9, display: 'grid', placeItems: 'center', background: C.softBg, border: `1px solid ${C.stroke}`, color: C.accent },
      children: jsx(Codicon, { name: 'dashboard', size: 19 })
    }),
    jsxs('div', { style: { flex: '1 1 220px', minWidth: 200 }, children: [
      jsx('div', { style: { fontSize: 20, fontWeight: 650, color: C.primary, letterSpacing: '-0.01em' }, children: 'Boards' }),
      jsx('div', { style: { fontSize: 12.5, color: C.tertiary, marginTop: 3 }, children: 'Every board across your VMs, hosts and agents' })
    ] }),
    jsx('div', { style: { marginLeft: 'auto' }, children: jsx(Button, {
      variant: 'default',
      size: 'xs',
      type: 'button',
      onClick: () => setEditor({ mode: 'create', target: null }),
      children: jsxs('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 4 }, children: [
        jsx(Codicon, { key: 'ic', name: 'add', size: 12 }),
        'New board'
      ] })
    }) })
  ] })

  if (loading) {
    return jsxs('div', { style: { height: '100%', overflowY: 'auto', padding: '24px 28px 40px' }, children: [
      header,
      jsxs('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))', gap: 14 }, children: [
        jsx(Skeleton, { style: { height: 120, borderRadius: 12 } }),
        jsx(Skeleton, { style: { height: 120, borderRadius: 12 } }),
        jsx(Skeleton, { style: { height: 120, borderRadius: 12 } })
      ] })
    ] })
  }

  const renderCard = (b, a, g) => {
    const target = { connectionId: g.connectionId, routeProfile: a.target.routeProfile, agent: a.agent, label: g.label, handle: a.handle }
    const route = routeForBoard(target, b.id)
    return jsx(HoverRow, {
      onActivate: () => host.navigate(route),
      style: { ...cardStyle, height: '100%', width: '100%', flexDirection: 'column', alignItems: 'stretch', gap: 8, padding: '16px 18px' },
      children: hover => jsxs('div', { style: { display: 'flex', alignItems: 'flex-start', gap: 10, width: '100%' }, children: [
        jsx('div', { style: { width: 30, height: 30, borderRadius: 8, display: 'grid', placeItems: 'center', background: C.softBg, border: `1px solid ${C.stroke}`, color: hover ? C.accent : C.secondary }, children: jsx(Codicon, { name: b.icon || 'dashboard', size: 16 }) }),
        jsxs('div', { style: { flex: '1 1 auto', minWidth: 0, display: 'flex', flexDirection: 'column' }, children: [
          jsx('div', { style: { fontSize: 13.5, fontWeight: 600, color: hover ? C.accent : C.primary, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, children: b.title }),
          jsx('div', { style: { fontSize: 11.5, color: C.tertiary, marginTop: 2, lineHeight: 1.4, overflow: 'hidden', display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', minHeight: 30 }, children: b.description || b.id }),
          jsxs('div', { style: { display: 'flex', gap: 6, marginTop: 'auto', paddingTop: 8 }, children: [
            jsx(Button, {
              variant: 'secondary', size: 'xs', type: 'button',
              onClick: e => { e.stopPropagation(); setEditor({ mode: 'edit', boardId: b.id, target }) },
              children: jsxs('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 4 }, children: [jsx(Codicon, { key: 'ic', name: 'edit', size: 11 }), 'Edit'] })
            }),
            jsx(Button, {
              variant: 'secondary', size: 'xs', type: 'button',
              onClick: e => { e.stopPropagation(); setToDelete({ id: b.id, title: b.title, target }) },
              children: jsxs('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 4 }, children: [jsx(Codicon, { key: 'ic', name: 'trash', size: 11 }), 'Delete'] })
            })
          ] })
        ] })
      ] })
    }, `board-${g.connectionId}-${a.agent}-${b.id}`)
  }

  const visibleGroups = groups
    .map(g => ({ ...g, agents: g.agents.filter(a => a.boards.length > 0) }))
    .filter(g => g.agents.length > 0)
  const showGroupHeaders = visibleGroups.length > 1 || visibleGroups.some(g => g.agents.length > 1)

  const editorApi = editor ? targetApi(editor.target || null, rest, agent) : null
  const deleteApi = toDelete ? targetApi(toDelete.target || null, rest, agent) : null

  return jsxs('div', { style: { height: '100%', overflowY: 'auto', padding: '24px 28px 40px' }, children: [
    header,
    total === 0
      ? jsxs('div', { style: { ...cardStyle, fontSize: 13, color: C.secondary, display: 'flex', flexDirection: 'column', gap: 6 }, children: [
          jsx('div', { style: { fontWeight: 600, color: C.primary }, children: 'No boards yet' }),
          jsx('div', { children: 'Use “New board”, or add a JSON file to ~/.hermes/boards/ on any VM.' })
        ] })
      : visibleGroups.map(g =>
          jsxs('div', { key: g.key, style: { marginBottom: 22 }, children: [
            showGroupHeaders
              ? jsxs('div', { style: { display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 8 }, children: [
                  jsx(Codicon, { name: 'server', size: 13, style: { color: C.tertiary, alignSelf: 'center' } }),
                  jsx('div', { style: { fontSize: 13, fontWeight: 650, color: C.primary }, children: g.label }),
                  jsx('div', { style: { fontSize: 11.5, color: C.tertiary }, children: `${g.agents.reduce((n, a) => n + a.boards.length, 0)} board${g.agents.reduce((n, a) => n + a.boards.length, 0) === 1 ? '' : 's'}` })
                ] })
              : null,
            g.agents.map(a =>
              jsxs('div', { key: `${g.connectionId}-${a.agent}`, style: { marginBottom: 12 }, children: [
                visibleGroups.some(x => x.agents.length > 1)
                  ? jsx('div', { style: { fontSize: 10.5, fontWeight: 600, color: C.tertiary, textTransform: 'uppercase', letterSpacing: '0.07em', margin: '2px 0 8px' }, children: a.handle })
                  : null,
                jsx('div', {
                  style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))', gap: 14, alignItems: 'stretch' },
                  children: a.boards.map(b => renderCard(b, a, g))
                })
              ] }, `${a.agent}`)
            )
          ] }, g.key)
        ),
    jsx('div', { style: { marginTop: 4, fontSize: 11, color: C.tertiary }, children: 'Boards live as JSON files in <hermes home>/boards/. Use New board / Edit / Delete here, or edit the file directly.' }),
    editor
      ? jsx(BoardEditor, {
          rest,
          api: editorApi,
          mode: editor.mode,
          boardId: editor.boardId,
          onClose: () => setEditor(null),
          onSaved: () => query.refetch()
        })
      : null,
    toDelete
      ? jsx(DeleteBoardDialog, {
          rest,
          api: deleteApi,
          boardId: toDelete.id,
          title: toDelete.title,
          onClose: () => setToDelete(null),
          onDeleted: () => {
            setToDelete(null)
            query.refetch()
          }
        })
      : null
  ] })
}

export default {
  id: ID,
  name: 'Boards',
  register(ctx) {
    const rest = (path, opts) => ctx.rest(path, opts)
    const openExternal = url => {
      try {
        if (ctx.os && typeof ctx.os.openExternal === 'function') return ctx.os.openExternal(url)
      } catch (err) {}
      try {
        window.open(url, '_blank', 'noopener,noreferrer')
      } catch (err) {}
      return undefined
    }

    ctx.registerMany([
      {
        id: 'index-page',
        area: ROUTES_AREA,
        data: { path: '/boards' },
        render: () => jsx(BoardsIndexPage, { rest, openExternal })
      },
      {
        id: 'index-nav',
        area: SIDEBAR_NAV_AREA,
        data: { path: '/boards', label: 'Boards', codicon: 'dashboard' }
      },
      {
        id: 'cmd-boards',
        area: PALETTE_AREA,
        data: {
          id: 'boards.open',
          label: 'Open Boards',
          keywords: ['boards', 'dashboard', 'dashboards'],
          run: () => host.navigate('/boards')
        }
      }
    ])

    // Rows for every configured VM/host/agent, with group headers so the
    // sidebar shows which boards belong to which source. Each board route
    // carries its (connection, profile, board) so it loads from the right
    // backend regardless of which agent is focused.
    const have = new Map() // row key -> disposers
    const rowLabels = new Map() // row key -> label currently registered (arrow updates)
    const removeRow = key => {
      const disposers = have.get(key)
      if (!disposers) return
      have.delete(key)
      rowLabels.delete(key)
      for (const dispose of disposers) {
        try {
          dispose()
        } catch (err) {}
      }
    }
    const addRow = (key, items, label) => {
      if (have.has(key)) {
        if (label === undefined || rowLabels.get(key) === label) return
        removeRow(key) // label changed (collapse arrow): re-register at the same order slot
      }
      try {
        have.set(key, items.map(c => ctx.register(c)))
        if (label !== undefined) rowLabels.set(key, label)
      } catch (err) {}
    }
    // Collapse hides rows through a sidebarNav.prefs contribution instead of
    // unregistering them: rows keep their registration order/position in the
    // rail, so expanding never appends a sublist at the end.
    let prefDispose = null
    let hiddenSig = ''
    const setHiddenRows = ids => {
      const sig = ids.slice().sort().join(',')
      if (sig === hiddenSig) return
      hiddenSig = sig
      if (prefDispose) {
        try {
          prefDispose()
        } catch (err) {}
        prefDispose = null
      }
      if (ids.length) {
        try {
          prefDispose = ctx.register({ id: 'collapse-hide', area: 'sidebarNav.prefs', order: 5, data: { hide: ids } })
        } catch (err) {
          prefDispose = null
        }
      }
    }
    let lastVisible = []
    const renderVisibleRows = visible => {
      lastVisible = visible
      // Always group under the host header (even for a single local host, as on the Webapp)
      // so the hierarchy/collapse behaves the same on Desktop and Web.
      const hierarchy = visible.length > 0
      const collapsedMap = readCollapsed()
      const curAgent = currentAgent()
      let curConn = null
      try {
        curConn = host.activeConnectionId ? host.activeConnectionId() : null
      } catch (err) {}
      const desired = new Set()
      const hidden = []
      const navRows = [] // { id, label, level, parentKey, hidden } for indent CSS
      let order = 210
      const add = (key, items, label) => {
        desired.add(key)
        addRow(key, items, label)
      }
      for (const g of visible) {
        const gslug = slugifyKey(g.connectionId || g.label || 'local')
        const collapsed = Boolean(hierarchy && collapsedMap[gslug])
        if (hierarchy) {
          const label = `${g.label}  ${collapsed ? '▸' : '▾'}`
          add(
            `grp-${gslug}`,
            [
              { id: `board-grp-${gslug}`, area: SIDEBAR_NAV_AREA, order: order, data: { path: `/boards/group/${encodeURIComponent(gslug)}`, label, codicon: 'server' } },
              { id: `board-grp-toggle-${gslug}`, area: ROUTES_AREA, data: { path: `/boards/group/${encodeURIComponent(gslug)}` }, render: () => jsx(ToggleGroupPage, { groupSlug: gslug }) }
            ],
            label
          )
          order++
        }
        const multiAgent = g.agents.length > 1
        for (const a of g.agents) {
          const aslug = slugifyKey(a.agent)
          if (hierarchy && multiAgent) {
            const agId = `board-ag-${gslug}-${aslug}`
            add(`ag-${gslug}-${aslug}`, [
              { id: agId, area: SIDEBAR_NAV_AREA, order: order++, data: { path: '/boards', label: a.handle, codicon: 'account' } }
            ])
            navRows.push({ id: `ag-${gslug}-${aslug}`, navId: agId, label: a.handle, level: 1, hidden: collapsed, parentKey: `grp-${gslug}` })
            if (collapsed) hidden.push(`${ID}:${agId}`)
          }
          const target = { connectionId: g.connectionId, routeProfile: a.target.routeProfile, agent: a.agent, label: g.label, handle: a.handle }
          for (const b of a.boards) {
            const bslug = slugifyKey(b.id)
            const routePath = routeForBoard(target, b.id)
            const label = b.title || b.id
            const icon = b.icon || 'dashboard'
            // Nesting levels: a board under a single-agent VM aligns with the VM
            // title (level 1); a board under an agent aligns with the agent
            // title (level 2). The row's icon wrapper is indented, keeping the
            // row's own icon→title gap exactly like the VM row.
            const level = hierarchy ? (multiAgent ? 2 : 1) : 0
            const navId = `board-nav-${gslug}-${aslug}-${bslug}`
            add(`board-${gslug}-${aslug}-${bslug}`, [
              { id: navId, area: SIDEBAR_NAV_AREA, order: order++, data: { path: routePath, label, codicon: icon } },
              { id: `board-page-${gslug}-${aslug}-${bslug}`, area: ROUTES_AREA, data: { path: routePath }, render: () => jsx(BoardPage, { rest, openExternal, boardId: b.id, target }) },
              {
                id: `board-cmd-${gslug}-${aslug}-${bslug}`,
                area: PALETTE_AREA,
                data: {
                  id: `boards.open.${gslug}.${aslug}.${b.id}`,
                  label: `Open board: ${b.title || b.id} (${g.label}${multiAgent ? ' · ' + a.handle : ''})`,
                  keywords: ['board', 'boards', b.id, b.title || '', g.label, a.handle],
                  run: () => host.navigate(routePath)
                }
              }
            ])
            navRows.push({ id: `board-${gslug}-${aslug}-${bslug}`, navId, label, level, hidden: collapsed, parentKey: multiAgent ? `ag-${gslug}-${aslug}` : `grp-${gslug}` })
            if (collapsed) hidden.push(`${ID}:${navId}`)
            const isCurrent = (!g.connectionId || g.connectionId === curConn) && a.target.routeProfile === curAgent
            if (isCurrent && !hierarchy) {
              add(`legacy-${bslug}`, [
                { id: `board-legacy-${bslug}`, area: ROUTES_AREA, data: { path: `/boards/${b.id}` }, render: () => jsx(BoardPage, { rest, openExternal, boardId: b.id }) }
              ])
            }
          }
        }
      }
      // Indent CSS: one level = glyph + row gap (26px at full rail width) and it
      // tracks the rail's collapse animation through --nav-p/--nav-glyph-size.
      const counts = {}
      for (const row of navRows) counts[row.label] = (counts[row.label] || 0) + 1
      let visibleIdx = 0
      let css = ''
      const indentOf = level =>
        `calc((var(--nav-glyph-size,1rem) + (1rem - .375rem * var(--nav-p,1))) * ${level})`
      for (const row of navRows) {
        if (!row.hidden) visibleIdx++
        if (!row.level || row.hidden) continue
        const ind = indentOf(row.level)
        // classic shell: the row carries data-tour="sidebar-nav-<contribution id>"
        css += `button[data-tour="sidebar-nav-${ID}:${cssAttr(row.navId)}"]>.codicon{margin-left:${ind}!important}`
        // portal shell: row button has aria-label = label; the icon wrapper moves
        const attr = `[aria-label="${cssAttr(row.label)}"]`
        if (counts[row.label] === 1) {
          css += `[data-slot="rail-plugins"]>button.portal-nav-row${attr}>.portal-nav-row-icon{margin-inline-start:${ind}!important}`
        } else {
          css += `[data-slot="rail-plugins"]>button.portal-nav-row:nth-child(${visibleIdx})${attr}>.portal-nav-row-icon{margin-inline-start:${ind}!important}`
        }
      }
      applyNavIndentCss(css)
      setHiddenRows(hidden)
      for (const key of [...have.keys()]) {
        if (!desired.has(key)) removeRow(key)
      }
    }
    relayoutNow = () => renderVisibleRows(lastVisible)
    let syncSeq = 0
    const syncBoards = async attempt => {
      const seq = ++syncSeq
      let groups = []
      try {
        groups = await collectAllBoards(rest)
      } catch (err) {
        groups = []
      }
      if (seq !== syncSeq) return // newer sync superseded this one
      const visible = groups
        .map(g => ({ ...g, agents: g.agents.filter(a => a.boards && a.boards.length > 0) }))
        .filter(g => g.agents.length > 0)
      const anyOk = groups.some(g => g.agents.some(a => a.ok))
      if (!anyOk) {
        // nothing answered (gateway still connecting / profile not served): keep existing rows, retry
        if (attempt < 8) ctx.setTimeout(() => syncBoards(attempt + 1), Math.min(15000, 1500 * (attempt + 1)))
        return
      }
      renderVisibleRows(visible)
    }
    refreshBoardNav = () => {
      syncBoards(99)
    }
    syncBoards(0)
    try {
      ctx.setInterval(() => syncBoards(99), 30000)
    } catch (err) {}
    // Follow the focused agent / gateway so rows stay fresh when the user
    // switches sessions or connections.
    try {
      const atoms = [host.state && host.state.profile, host.state && host.state.gatewayProfile, host.state && host.state.gateway]
      const unsubs = []
      for (const atom of atoms) {
        if (atom && typeof atom.subscribe === 'function') {
          unsubs.push(atom.subscribe(() => syncBoards(99)))
        }
      }
      if (unsubs.length && typeof ctx.onDispose === 'function') {
        ctx.onDispose(() => {
          for (const unsub of unsubs) {
            try {
              unsub()
            } catch (err) {}
          }
        })
      }
    } catch (err) {}
  }
}
