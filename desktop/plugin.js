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
  useQuery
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

const cardStyle = {
  border: `1px solid ${C.stroke}`,
  borderRadius: 10,
  background: C.softBg,
  padding: '14px 16px'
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

function Stat({ label, value, hint }) {
  return jsxs('div', {
    style: { ...cardStyle, flex: '1 1 160px', minWidth: 160 },
    children: [
      jsx('div', { style: { fontSize: 11, color: C.tertiary, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: label }),
      jsx('div', { style: { fontSize: 22, fontWeight: 600, color: C.primary, lineHeight: 1.25, marginTop: 2 }, children: value }),
      hint ? jsx('div', { style: { fontSize: 11, color: C.tertiary, marginTop: 2 }, children: hint }) : null
    ]
  })
}

function Card({ title, right, children }) {
  return jsxs('div', {
    style: { ...cardStyle, display: 'flex', flexDirection: 'column', gap: 10, minWidth: 0 },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
        children: [
          jsx('div', { style: { fontSize: 12, fontWeight: 600, color: C.secondary, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: title }),
          right || null
        ]
      }),
      children
    ]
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
  if (!src) return jsx('div', { style: { fontSize: 12, color: C.tertiary }, children: 'No source configured.' })
  if (!src.ok) return jsx('div', { style: { fontSize: 12, color: C.danger }, children: src.error || 'source failed' })
  const list = Array.isArray(src.data) ? src.data : [src.data]
  return jsx('div', {
    style: { display: 'flex', flexWrap: 'wrap', gap: 12, fontSize: 12 },
    children: list.map((p, i) =>
      jsxs(
        'span',
        {
          style: { display: 'inline-flex', alignItems: 'center', gap: 5, color: C.secondary },
          children: [
            jsx(StatusDot, { key: 'd', tone: p.ok ? 'good' : 'bad' }),
            jsx('span', {
              children: p.ok
                ? `${p.name || p.url} · HTTP ${p.status} in ${p.ms} ms`
                : `${p.name || p.url} · ${p.error || `HTTP ${p.status || 'ERR'}`}`
            })
          ]
        },
        `probe-${i}`
      )
    )
  })
}

function ListSection({ section, src, openExternal, onOpenDetail }) {
  if (!src) return jsx('div', { style: { fontSize: 12, color: C.tertiary }, children: 'No source configured.' })
  if (!src.ok) return jsx('div', { style: { fontSize: 12, color: C.danger, lineHeight: 1.45 }, children: src.error || 'source failed' })
  const rows = pick(src.data, section.path)
  if (!Array.isArray(rows)) {
    return jsx('div', { style: { fontSize: 12, color: C.tertiary }, children: 'Source returned no list at the configured path.' })
  }
  if (rows.length === 0) return jsx('div', { style: { fontSize: 12, color: C.tertiary }, children: section.empty || 'Nothing to show.' })
  const map = section.item || {}
  const limit = Number(section.limit) || 20
  const subParts = Array.isArray(map.subtitle) ? map.subtitle : map.subtitle ? [map.subtitle] : []
  return jsx('div', {
    style: { display: 'flex', flexDirection: 'column', gap: 6 },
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
      if (typeof url === 'string' && /^https?:\/\//.test(url)) open = () => openExternal(url)
      else if (detail && onOpenDetail) {
        const param = detail.param || 'id'
        const value = pick(row, detail.valuePath || param)
        if (value !== undefined && value !== null && value !== '') {
          open = () => onOpenDetail({ source: detail.source, param, value, title })
        }
      }
      return jsx(
        HoverRow,
        {
          onActivate: open,
          children: hover =>
            jsxs('div', {
              style: { display: 'flex', alignItems: 'baseline', gap: 8, flex: '1 1 auto', minWidth: 0 },
              children: [
                jsxs('div', { key: 't', style: { flex: '1 1 auto', minWidth: 0 }, children: [
                  jsx('div', { key: 'ti', style: { color: hover ? C.accent : C.primary }, children: title }),
                  subtitle || meta
                    ? jsx('div', { key: 'su', style: { fontSize: 11, color: C.tertiary, marginTop: 2 }, children: [subtitle, meta].filter(Boolean).join(' · ') })
                    : null
                ] }),
                badge !== undefined && badge !== null && badge !== ''
                  ? jsx(Badge, { key: 'b', variant: 'outline', size: 'xs', children: display(badge) })
                  : null,
                open
                  ? jsx(Codicon, { key: 'ic', name: typeof url === 'string' && url ? 'link-external' : 'eye', size: 12, style: { color: hover ? C.accent : C.tertiary, flex: '0 0 auto', alignSelf: 'center' } })
                  : null
              ]
            })
        },
        `row-${i}`
      )
    })
  })
}

function TableSection({ section, src }) {
  if (!src) return jsx('div', { style: { fontSize: 12, color: C.tertiary }, children: 'No source configured.' })
  if (!src.ok) return jsx('div', { style: { fontSize: 12, color: C.danger }, children: src.error || 'source failed' })
  const rows = pick(src.data, section.path)
  const columns = section.columns || []
  if (!Array.isArray(rows) || columns.length === 0) {
    return jsx('div', { style: { fontSize: 12, color: C.tertiary }, children: 'Source returned no table rows.' })
  }
  const limit = Number(section.limit) || 25
  const cell = { padding: '4px 8px 4px 0', textAlign: 'left', verticalAlign: 'top' }
  return jsx('div', {
    style: { overflowX: 'auto' },
    children: jsxs('table', {
      style: { borderCollapse: 'collapse', fontSize: 12, width: '100%' },
      children: [
        jsx('thead', {
          key: 'h',
          children: jsx('tr', {
            children: columns.map((c, i) =>
              jsx('th', { style: { ...cell, color: C.tertiary, fontWeight: 600, fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.04em' }, children: c.label || c.key }, `h-${i}`)
            )
          })
        }),
        jsx('tbody', {
          key: 'b',
          children: rows.slice(0, limit).map((row, ri) =>
            jsx(
              'tr',
              {
                style: { borderTop: `1px solid ${C.stroke}` },
                children: columns.map((c, ci) =>
                  jsx('td', { style: { ...cell, color: C.secondary }, children: display(pick(row, c.key)) }, `c-${ri}-${ci}`)
                )
              },
              `r-${ri}`
            )
          )
        })
      ]
    })
  })
}

function MarkdownSection({ section, src }) {
  if (!src) return jsx('div', { style: { fontSize: 12, color: C.tertiary }, children: 'No source configured.' })
  if (!src.ok) return jsx('div', { style: { fontSize: 12, color: C.danger }, children: src.error || 'source failed' })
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
    style: {
      whiteSpace: 'pre-wrap',
      fontSize: 12,
      lineHeight: 1.5,
      color: C.secondary,
      overflowY: 'auto',
      maxHeight: section.maxHeight ? Number(section.maxHeight) : undefined
    },
    children: text || '(empty)'
  })
}

function LinksSection({ section, src, openExternal }) {
  let items = section.items
  if (!Array.isArray(items) && src && src.ok) {
    const picked = pick(src.data, section.path)
    if (Array.isArray(picked)) items = picked
  }
  if (!Array.isArray(items) || items.length === 0) {
    const err = sourceError(src)
    return jsx('div', { style: { fontSize: 12, color: err ? C.danger : C.tertiary }, children: err || 'No links.' })
  }
  return jsx('div', {
    style: { display: 'flex', flexDirection: 'column', gap: 4 },
    children: items.map((it, i) =>
      jsx(HoverRow, {
        onActivate: () => openExternal(it.url),
        children: hover =>
          jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 6, flex: '1 1 auto', minWidth: 0 }, children: [
            jsx('span', { style: { color: hover ? C.accent : C.primary, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: it.label || it.url }),
            jsx(Codicon, { name: 'link-external', size: 12, style: { color: hover ? C.accent : C.tertiary, flex: '0 0 auto' } })
          ] })
      }, `lnk-${i}`)
    )
  })
}

function SectionBody({ section, src, openExternal, onOpenDetail }) {
  const type = String(section.type || 'markdown').toLowerCase()
  if (type === 'probes') return jsx(Probes, { src })
  if (type === 'list') return jsx(ListSection, { section, src, openExternal, onOpenDetail })
  if (type === 'table') return jsx(TableSection, { section, src })
  if (type === 'links') return jsx(LinksSection, { section, src, openExternal })
  return jsx(MarkdownSection, { section, src })
}

function DetailModal({ rest, boardId, detail, onClose, openExternal }) {
  const q = useQuery({
    queryKey: ['boards', 'source', boardId, detail && detail.source, detail && detail.value],
    queryFn: () => {
      const p = detail.param || 'id'
      return rest(
        `/source?board=${encodeURIComponent(boardId)}&name=${encodeURIComponent(detail.source)}&${encodeURIComponent(p)}=${encodeURIComponent(detail.value)}`
      )
    },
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
                    whiteSpace: 'pre-wrap',
                    fontSize: 13,
                    lineHeight: 1.5,
                    color: C.primary,
                    overflowY: 'auto',
                    maxHeight: 'min(58vh, 560px)',
                    border: `1px solid ${C.stroke}`,
                    borderRadius: 8,
                    padding: '10px 12px',
                    background: 'color-mix(in srgb, var(--foreground, currentColor) 3%, transparent)'
                  },
                  children: text || '(empty)'
                }),
                links.length > 0
                  ? jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 }, children: [
                      jsx('div', { style: { fontSize: 11, color: C.tertiary, textTransform: 'uppercase', letterSpacing: '0.04em' }, children: 'Links' }),
                      ...links.slice(0, 8).map((url, i) =>
                        jsx('div', {
                          key: `dl-${i}`,
                          role: 'link',
                          tabIndex: 0,
                          title: 'Open in browser',
                          onClick: () => openExternal(url),
                          onKeyDown: e => {
                            if (e.key === 'Enter') openExternal(url)
                          },
                          style: { fontSize: 12, color: C.accent, cursor: 'pointer', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', textDecoration: 'underline', textUnderlineOffset: 2 },
                          children: url
                        })
                      )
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

function BoardPage({ rest, openExternal, boardId }) {
  const query = useQuery({
    queryKey: ['boards', 'run', boardId],
    queryFn: () => rest(`/run?board=${encodeURIComponent(boardId)}`),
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
          jsx('div', { style: { fontSize: 18, fontWeight: 600, color: C.primary, lineHeight: 1.2 }, children: board.title || boardId }),
          jsx('div', {
            style: { fontSize: 12, color: C.tertiary, marginTop: 2 },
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
    return jsxs('div', { style: { height: '100%', overflowY: 'auto', padding: '20px 24px 32px' }, children: [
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

  return jsxs('div', { style: { height: '100%', overflowY: 'auto', padding: '20px 24px 32px' }, children: [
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
          style: { display: 'flex', gap: 12, flexWrap: 'wrap', marginBottom: 16 },
          children: stats.map((s, i) => {
            const src = s.source ? sources[s.source] : null
            const value = s.value !== undefined ? s.value : src && src.ok ? pick(src.data, s.path) : undefined
            let hint = s.hint || ''
            if (!hint && s.hintSource && sources[s.hintSource]) {
              const hs = sources[s.hintSource]
              hint = hs.ok ? display(pick(hs.data, s.hintPath)) : hs.error || ''
            }
            if (!hint && src && src.ok === false) hint = src.error || ''
            return jsx(Stat, { label: s.label || `stat ${i + 1}`, value: display(value), hint }, `stat-${i}`)
          })
        })
      : null,
    ok && sections.length > 0
      ? jsx('div', {
          style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(380px, 1fr))', gap: 14 },
          children: sections.map((section, i) => {
            const src = section.source ? sources[section.source] : null
            const wide = section.wide === true || String(section.type || '').toLowerCase() === 'table'
            return jsx(
              'div',
              { style: wide ? { gridColumn: '1 / -1' } : undefined, children: jsx(Card, {
                title: section.title || section.source || `Section ${i + 1}`,
                right: section.source && sources[section.source] ? jsx(Badge, { size: 'xs', variant: 'outline', children: `${sources[section.source].ms || 0} ms` }) : null,
                children: jsx(SectionBody, { section, src, openExternal, onOpenDetail: setDetail })
              }) },
              `sec-${i}`
            )
          })
        })
      : ok
        ? jsx('div', { style: { ...cardStyle, fontSize: 13, color: C.secondary }, children: 'This board has no sections yet — add some to its JSON file.' })
        : null,
    jsx('div', {
      style: { marginTop: 16, fontSize: 11, color: C.tertiary },
      children: `Board definition: <hermes home>/boards/${boardId}.json · refreshes every ${board.refreshSeconds || 60} s while open`
    }),
    jsx(DetailModal, { rest, boardId, detail, onClose: () => setDetail(null), openExternal }),
    editing
      ? jsx(BoardEditor, {
          rest,
          mode: 'edit',
          boardId,
          onClose: () => setEditing(false),
          onSaved: () => query.refetch()
        })
      : null,
    confirmDelete
      ? jsx(DeleteBoardDialog, {
          rest,
          boardId,
          title: board.title || boardId,
          onClose: () => setConfirmDelete(false),
          onDeleted: () => {
            setConfirmDelete(false)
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

function BoardEditor({ rest, mode, boardId, onClose, onSaved }) {
  const isNew = mode === 'create'
  const q = useQuery({
    queryKey: ['boards', 'file', boardId],
    queryFn: () => rest(`/board?id=${encodeURIComponent(boardId)}`),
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
      const res = await rest('/board', { method: 'POST', body: { id, text } })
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

function DeleteBoardDialog({ rest, boardId, title, onClose, onDeleted }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const del = async () => {
    setBusy(true)
    setError('')
    try {
      const res = await rest(`/board?id=${encodeURIComponent(boardId)}`, { method: 'DELETE' })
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
  const query = useQuery({
    queryKey: ['boards', 'list'],
    queryFn: () => rest('/boards'),
    staleTime: 30000
  })
  const list = (query.data && query.data.boards) || []
  const dirs = (query.data && query.data.dirs) || []
  const loading = query.isLoading && !query.data
  const [editor, setEditor] = useState(null)
  const [toDelete, setToDelete] = useState(null)

  const header = jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 16 }, children: [
    jsx('div', {
      style: { width: 36, height: 36, borderRadius: 9, display: 'grid', placeItems: 'center', background: C.softBg, border: `1px solid ${C.stroke}`, color: C.accent },
      children: jsx(Codicon, { name: 'dashboard', size: 19 })
    }),
    jsxs('div', { style: { flex: '1 1 220px', minWidth: 200 }, children: [
      jsx('div', { style: { fontSize: 18, fontWeight: 600, color: C.primary }, children: 'Boards' }),
      jsx('div', { style: { fontSize: 12, color: C.tertiary, marginTop: 2 }, children: 'Dashboards defined as JSON files in the boards folder' })
    ] }),
    jsx('div', { style: { marginLeft: 'auto' }, children: jsx(Button, {
      variant: 'default',
      size: 'xs',
      type: 'button',
      onClick: () => setEditor({ mode: 'create' }),
      children: jsxs('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 4 }, children: [
        jsx(Codicon, { key: 'ic', name: 'add', size: 12 }),
        'New board'
      ] })
    }) })
  ] })

  if (loading) {
    return jsxs('div', { style: { height: '100%', overflowY: 'auto', padding: '20px 24px 32px' }, children: [
      header,
      jsxs('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 14 }, children: [
        jsx(Skeleton, { style: { height: 96, borderRadius: 10 } }),
        jsx(Skeleton, { style: { height: 96, borderRadius: 10 } })
      ] })
    ] })
  }

  return jsxs('div', { style: { height: '100%', overflowY: 'auto', padding: '20px 24px 32px' }, children: [
    header,
    list.length === 0
      ? jsxs('div', { style: { ...cardStyle, fontSize: 13, color: C.secondary, display: 'flex', flexDirection: 'column', gap: 6 }, children: [
          jsx('div', { style: { fontWeight: 600, color: C.primary }, children: 'No boards yet' }),
          jsx('div', { children: 'Add a JSON file to one of these folders and it shows up here:' }),
          dirs.length
            ? dirs.map((d, i) => jsx('code', { key: d, style: { fontSize: 12, color: C.accent }, children: d }))
            : null
        ] })
      : jsx('div', {
          style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 14 },
          children: list.map(b => jsx(HoverRow, {
            onActivate: () => host.navigate(`/boards/${b.id}`),
            style: { ...cardStyle, flexDirection: 'column', alignItems: 'flex-start', gap: 6, padding: '14px 16px' },
            children: hover => jsxs('div', { style: { display: 'flex', alignItems: 'flex-start', gap: 10, width: '100%' }, children: [
              jsx('div', { style: { width: 30, height: 30, borderRadius: 8, display: 'grid', placeItems: 'center', background: C.softBg, border: `1px solid ${C.stroke}`, color: hover ? C.accent : C.secondary }, children: jsx(Codicon, { name: b.icon || 'dashboard', size: 16 }) }),
              jsxs('div', { style: { flex: '1 1 auto', minWidth: 0 }, children: [
                jsx('div', { style: { fontSize: 13, fontWeight: 600, color: hover ? C.accent : C.primary }, children: b.title }),
                jsx('div', { style: { fontSize: 11, color: C.tertiary, marginTop: 2 }, children: b.description || b.id }),
                jsxs('div', { style: { display: 'flex', gap: 6, marginTop: 8 }, children: [
                  jsx(Button, {
                    variant: 'secondary',
                    size: 'xs',
                    type: 'button',
                    onClick: e => {
                      e.stopPropagation()
                      setEditor({ mode: 'edit', boardId: b.id })
                    },
                    children: jsxs('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 4 }, children: [
                      jsx(Codicon, { key: 'ic', name: 'edit', size: 11 }),
                      'Edit'
                    ] })
                  }),
                  jsx(Button, {
                    variant: 'secondary',
                    size: 'xs',
                    type: 'button',
                    onClick: e => {
                      e.stopPropagation()
                      setToDelete({ id: b.id, title: b.title })
                    },
                    children: jsxs('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 4 }, children: [
                      jsx(Codicon, { key: 'ic', name: 'trash', size: 11 }),
                      'Delete'
                    ] })
                  })
                ] })
              ] })
            ] })
          }, `board-${b.id}`))
        }),
    jsx('div', { style: { marginTop: 16, fontSize: 11, color: C.tertiary }, children: 'Boards live as JSON files in <hermes home>/boards/. Use New board / Edit / Delete here, or edit the file directly.' }),
    editor
      ? jsx(BoardEditor, {
          rest,
          mode: editor.mode,
          boardId: editor.boardId,
          onClose: () => setEditor(null),
          onSaved: () => query.refetch()
        })
      : null,
    toDelete
      ? jsx(DeleteBoardDialog, {
          rest,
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

    // One rail row + route per board, discovered from GET /boards. Late
    // registrations are fine (the app's contribution store is reactive). At app
    // boot the gateway may not be connected yet, so retry with backoff and keep
    // a slow poll to pick up boards added after the plugin loaded.
    const have = new Map() // board id -> disposers (so a removed board leaves the rail)
    const removeBoard = id => {
      const disposers = have.get(id)
      if (!disposers) return
      have.delete(id)
      for (const dispose of disposers) {
        try {
          dispose()
        } catch (err) {}
      }
    }
    const registerBoard = b => {
      if (!b || !b.id || have.has(b.id)) return
      try {
        const disposers = [
          ctx.register({
            id: `board-nav-${b.id}`,
            area: SIDEBAR_NAV_AREA,
            order: 210,
            data: { path: `/boards/${b.id}`, label: b.title || b.id, codicon: b.icon || 'dashboard' }
          }),
          ctx.register({
            id: `board-page-${b.id}`,
            area: ROUTES_AREA,
            data: { path: `/boards/${b.id}` },
            render: () => jsx(BoardPage, { rest, openExternal, boardId: b.id })
          }),
          ctx.register({
            id: `board-cmd-${b.id}`,
            area: PALETTE_AREA,
            data: {
              id: `boards.open.${b.id}`,
              label: `Open board: ${b.title || b.id}`,
              keywords: ['board', 'boards', b.id, b.title || ''],
              run: () => host.navigate(`/boards/${b.id}`)
            }
          })
        ]
        have.set(b.id, disposers)
      } catch (err) {}
    }
    const syncBoards = attempt => {
      rest('/boards')
        .then(res => {
          const boards = (res && res.boards) || []
          const ids = new Set(boards.map(b => b && b.id).filter(Boolean))
          for (const id of [...have.keys()]) {
            if (!ids.has(id)) removeBoard(id)
          }
          for (const b of boards) registerBoard(b)
          if (boards.length === 0 && attempt < 6) ctx.setTimeout(() => syncBoards(attempt + 1), 2000)
        })
        .catch(() => {
          if (attempt < 8) ctx.setTimeout(() => syncBoards(attempt + 1), Math.min(15000, 1500 * (attempt + 1)))
        })
    }
    refreshBoardNav = () => syncBoards(99)
    syncBoards(0)
    try {
      ctx.setInterval(() => syncBoards(99), 30000)
    } catch (err) {}
  }
}
