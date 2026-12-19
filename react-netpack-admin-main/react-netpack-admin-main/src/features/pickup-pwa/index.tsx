import { useState, useEffect, useMemo, useRef, useCallback } from 'react'
import {
  Truck,
  Phone,
  MapPin,
  Scale,
  Camera,
  CheckCircle2,
  Clock,
  Search,
  Volume2,
  VolumeX,
  Navigation,
  Copy,
  Check,
  RefreshCw,
  Box as BoxIcon,
  Plus,
  Trash2,
  Radio,
  X,
  User,
  Lock,
  Eye,
  EyeOff,
  Bike,
  LogOut,
  ChevronDown,
  ChevronUp,
  Image as ImageIcon,
  MessageCircle,
  Sparkles,
  Bell,
} from 'lucide-react'
import { toast } from 'sonner'
import { ModernFloatingNotificationBanner, type ModernNotificationData } from '@/components/ModernFloatingNotificationBanner'
import { ContactOptionsModal, type ContactTarget } from '@/components/ContactOptionsModal'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardFooter, CardHeader } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { ThemeSwitch } from '@/components/theme-switch'
import { SERVER_URL } from '@/constants/endpoint'
import { riderSetupIncomplete, useRiderPwa } from './use-rider-pwa'
import { RiderAppSetup } from './rider-app-setup'

const API_BASE = SERVER_URL

// Rider session token, falling back to an admin token when an admin opens the rider page
function riderAuthHeaders(): Record<string, string> {
  const token = localStorage.getItem('netpack_rider_token') || localStorage.getItem('token')
  return token ? { Authorization: `Bearer ${token}` } : {}
}

// Old Android WebView APK exposes window.NetPackNative; the PWA and browsers do not
const hasNativeBridge = () => typeof window !== 'undefined' && !!(window as any).NetPackNative


// ─── Web Audio Chime Synthesizer ─────────────────────────────────────────────
// Generates a crisp, dual-tone logistics alert ping (C5 -> G5) without external sound files
function playLogisticsAlertChime() {
  try {
    const AudioCtx = window.AudioContext || (window as any).webkitAudioContext
    if (!AudioCtx) return
    const ctx = new AudioCtx()

    const now = ctx.currentTime

    // Tone 1: 523.25 Hz (C5)
    const osc1 = ctx.createOscillator()
    const gain1 = ctx.createGain()
    osc1.type = 'sine'
    osc1.frequency.setValueAtTime(523.25, now)
    gain1.gain.setValueAtTime(0, now)
    gain1.gain.linearRampToValueAtTime(0.25, now + 0.03)
    gain1.gain.exponentialRampToValueAtTime(0.001, now + 0.18)
    osc1.connect(gain1)
    gain1.connect(ctx.destination)
    osc1.start(now)
    osc1.stop(now + 0.19)

    // Tone 2: 783.99 Hz (G5)
    const osc2 = ctx.createOscillator()
    const gain2 = ctx.createGain()
    osc2.type = 'sine'
    osc2.frequency.setValueAtTime(783.99, now + 0.15)
    gain2.gain.setValueAtTime(0, now + 0.15)
    gain2.gain.linearRampToValueAtTime(0.35, now + 0.18)
    gain2.gain.exponentialRampToValueAtTime(0.001, now + 0.45)
    osc2.connect(gain2)
    gain2.connect(ctx.destination)
    osc2.start(now + 0.15)
    osc2.stop(now + 0.46)
  } catch (err) {
    console.warn('Audio chime error:', err)
  }
}

function playSuccessChime() {
  try {
    const AudioCtx = window.AudioContext || (window as any).webkitAudioContext
    if (!AudioCtx) return
    const ctx = new AudioCtx()
    const now = ctx.currentTime

    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    osc.type = 'triangle'
    osc.frequency.setValueAtTime(659.25, now) // E5
    osc.frequency.exponentialRampToValueAtTime(880, now + 0.15) // A5
    gain.gain.setValueAtTime(0.2, now)
    gain.gain.exponentialRampToValueAtTime(0.001, now + 0.3)
    osc.connect(gain)
    gain.connect(ctx.destination)
    osc.start(now)
    osc.stop(now + 0.32)
  } catch {}
}

// A photo picked in the weigh screen. uploadedUrl is set once it has been sent
// to the server, so a retry after a dropped connection doesn't upload it again.
interface NewPhoto {
  key: string
  file: File
  previewUrl: string
  uploadedUrl?: string
}

let localKeySeq = 0
const nextLocalKey = () => `k${Date.now().toString(36)}${(localKeySeq++).toString(36)}`

// Smallest box number not used yet (1, 2, 3...)
function nextFreeBoxNo(list: { boxNo?: string }[]): string {
  const used = new Set(list.map((b) => parseInt(String(b.boxNo ?? ''), 10)).filter((n) => n > 0))
  let n = 1
  while (used.has(n)) n++
  return String(n)
}

// Box numbers must be exactly 1..N with no repeats, because invoices, packing
// lists and labels number boxes by their position. Returns an error or null.
function boxNoProblem(list: { boxNo?: string }[]): string | null {
  const nums = list.map((b) => parseInt(String(b.boxNo ?? ''), 10))
  if (nums.some((n) => !(n > 0))) return 'Every box needs a Box No.'
  const seen = new Set<number>()
  const dups = new Set<number>()
  nums.forEach((n) => (seen.has(n) ? dups.add(n) : seen.add(n)))
  if (dups.size) return `Box No ${[...dups].sort((a, b) => a - b).join(', ')} is used more than once.`
  const missing: number[] = []
  for (let i = 1; i <= list.length; i++) if (!seen.has(i)) missing.push(i)
  if (missing.length) {
    const tooBig = nums.filter((n) => n > list.length).sort((a, b) => a - b)
    return `There are ${list.length} boxes, so Box No must be 1 to ${list.length}. Missing: ${missing.join(', ')}${tooBig.length ? `; too high: ${tooBig.join(', ')}` : ''}.`
  }
  return null
}

// Safe upload size per request. The live web server rejects bodies over 1 MB
// with an error the browser shows only as "Failed to fetch".
const MAX_PHOTO_BYTES = 900 * 1024

function friendlyNetworkError(err: any, fallback: string): string {
  const msg = String(err?.message || '')
  if (err?.name === 'TypeError' || /failed to fetch|networkerror|load failed/i.test(msg)) {
    return 'Connection dropped or upload too large. Check your internet and tap again; photos already sent are kept.'
  }
  return msg || fallback
}

interface BoxItem {
  uid?: string
  boxNo?: string // number written on the carton; saved order follows it
  id?: number
  length: number | string
  breadth: number | string
  height: number | string
  weight: number | string
  quantity: number | string
  multiplier?: number | string
}

export default function PickupRiderPWA() {
  // Navigation & Filter Tabs: 'pending' | 'assigned' | 'picked_up' | 'all'
  const [activeTab, setActiveTab] = useState<'pending' | 'assigned' | 'picked_up' | 'all'>('pending')
  const [collectedFilter, setCollectedFilter] = useState<'24h' | 'all'>('24h')
  const [searchQuery, setSearchQuery] = useState<string>('')

  // Pickups Data
  const [pickups, setPickups] = useState<any[]>([])
  const [loading, setLoading] = useState<boolean>(true)
  const [refreshing, setRefreshing] = useState<boolean>(false)
  const [lastSyncTime, setLastSyncTime] = useState<Date>(new Date())

  // Rider Status & Settings
  const [isOnline, setIsOnline] = useState<boolean>(() => {
    return localStorage.getItem('netpack_rider_online') !== 'false'
  })
  const [soundEnabled, setSoundEnabled] = useState<boolean>(() => {
    return localStorage.getItem('netpack_rider_sound') !== 'false'
  })
  const [newPickupAlert, setNewPickupAlert] = useState<any | null>(null)
  const [modernPickupAlert, setModernPickupAlert] = useState<ModernNotificationData | null>(null)
  const [copiedTracking, setCopiedTracking] = useState<string | null>(null)
  const [contactTarget, setContactTarget] = useState<ContactTarget | null>(null)

  // Rider Authentication State
  const [riderToken, setRiderToken] = useState<string | null>(() => {
    return typeof window !== 'undefined' ? localStorage.getItem('netpack_rider_token') : null
  })
  const [riderUser, setRiderUser] = useState<any | null>(() => {
    if (typeof window === 'undefined') return null
    const raw = localStorage.getItem('netpack_rider_user')
    if (!raw) return null
    try {
      return JSON.parse(raw)
    } catch {
      return null
    }
  })
  const [loginIdentifier, setLoginIdentifier] = useState<string>('')
  const [loginPassword, setLoginPassword] = useState<string>('')
  const [showLoginPassword, setShowLoginPassword] = useState<boolean>(false)
  const [loginLoading, setLoginLoading] = useState<boolean>(false)

  // Validate existing rider token on mount / change
  useEffect(() => {
    if (!riderToken) return
    fetch(`${API_BASE}/api/pickups/auth/validate-token`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: riderToken }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((res) => {
        if (res && res.valid && res.rider) {
          setRiderUser(res.rider)
          localStorage.setItem('netpack_rider_user', JSON.stringify(res.rider))
        } else if (res && res.valid === false) {
          setRiderToken(null)
          setRiderUser(null)
          localStorage.removeItem('netpack_rider_token')
          localStorage.removeItem('netpack_rider_user')
        }
      })
      .catch(() => {
        // Offline tolerance: maintain cached session
      })
  }, [riderToken])

  // Weigh Modal State
  const [selectedPickup, setSelectedPickup] = useState<any | null>(null)
  const [isWeighModalOpen, setIsWeighModalOpen] = useState<boolean>(false)
  const [actualWeight, setActualWeight] = useState<string>('')
  const [boxes, setBoxes] = useState<BoxItem[]>([
    { length: 30, breadth: 20, height: 20, weight: '', quantity: 1 },
  ])
  const [riderNotes, setRiderNotes] = useState<string>('')
  const [newPhotos, setNewPhotos] = useState<NewPhoto[]>([])
  const [existingImages, setExistingImages] = useState<string[]>([])
  const [submittingWeigh, setSubmittingWeigh] = useState<boolean>(false)
  const [photoProcessing, setPhotoProcessing] = useState<{ done: number; total: number } | null>(null)
  const [submitStage, setSubmitStage] = useState<string>('')
  const boxListEndRef = useRef<HTMLDivElement | null>(null)
  const newPhotosRef = useRef<NewPhoto[]>([])
  newPhotosRef.current = newPhotos
  // Free preview memory when the screen closes
  useEffect(() => () => newPhotosRef.current.forEach((p) => URL.revokeObjectURL(p.previewUrl)), [])
  const [expandedPickupIds, setExpandedPickupIds] = useState<number[]>([])

  const toggleExpandPickup = (id: number) => {
    setExpandedPickupIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    )
  }

  // Tracking last known pickup ID for delta alerts
  const lastKnownIdRef = useRef<number>(0)
  const isFirstLoadRef = useRef<boolean>(true)

  // Sync login status with Native Android APK wrapper
  useEffect(() => {
    if (riderToken && riderUser) {
      try {
        (window as any).NetPackNative?.onLogin?.(riderToken, JSON.stringify(riderUser))
      } catch {}
    } else {
      try {
        (window as any).NetPackNative?.onLogout?.()
      } catch {}
    }
  }, [riderToken, riderUser])

  // In-app version update listener
  const [updateAvailable, setUpdateAvailable] = useState<string | null>(null)
  const [remindLaterUpdate, setRemindLaterUpdate] = useState(() => {
    if (typeof window !== 'undefined') {
      return sessionStorage.getItem('netpack_rider_dismiss_update_prompt') === 'true'
    }
    return false
  })

  useEffect(() => {
    const checkVersion = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/app/version`)
        if (res.ok) {
          const data = await res.json()
          const currentLoadedVersion = '1.0.2'
          if (data.version && data.version !== currentLoadedVersion) {
            setUpdateAvailable(data.version)
          }
        }
      } catch {}
    }
    checkVersion()
    const timer = setInterval(checkVersion, 5 * 60 * 1000)
    return () => clearInterval(timer)
  }, [])

  // ─── Save Settings ────────────────────────────────────────────────────────
  const toggleOnline = (val: boolean) => {
    setIsOnline(val)
    localStorage.setItem('netpack_rider_online', String(val))
    if (val) {
      toast.success('You are ONLINE. Listening for incoming pickups.')
    } else {
      toast.info('You are OFFLINE. Pickup alerts are paused.')
    }
  }

  const toggleSound = (val: boolean) => {
    setSoundEnabled(val)
    localStorage.setItem('netpack_rider_sound', String(val))
    if (val) {
      playLogisticsAlertChime()
      toast.success('Audio chime enabled')
    } else {
      toast.info('Audio chime muted')
    }
  }

  // ─── Trigger In-App Notification ──────────────────────────────────
  const notifyNewPickup = useCallback(
    (pickup: any) => {
      // 1. Play Audio Chime
      if (soundEnabled) {
        playLogisticsAlertChime()
      }

      // 2. Vibrate Device
      if (typeof navigator !== 'undefined' && 'vibrate' in navigator) {
        try {
          navigator.vibrate([300, 100, 300, 100, 300])
        } catch {}
      }

      // 3. Modern Floating Banner Alert
      setNewPickupAlert(pickup)
      setTimeout(() => setNewPickupAlert(null), 12000)

      setModernPickupAlert({
        id: `pickup-${pickup.id || Date.now()}`,
        title: `🚨 Incoming Pickup: ${pickup.senderName || 'Customer'}`,
        message: `${pickup.pickupAddress || pickup.senderAddress || 'Kathmandu'} • ${pickup.commodity || 'Consignment'} (~${pickup.approximateWeight || '1.5'} kg)`,
        tracking: pickup.trackingNumber,
        type: 'pickup',
        actionLabel: 'Accept & Route',
        onAction: () => {
          handleStartRoute(pickup)
          setModernPickupAlert(null)
        },
      })
    },
    [soundEnabled]
  )

  // ─── Fetch Pickups List & Stats ───────────────────────────────────────────
  const fetchPickups = async (showSpinner = false) => {
    if (showSpinner) setRefreshing(true)
    try {
      const headers = riderAuthHeaders()

      // (The cards count from this rider's own list below)
      // 2. Pickups list: every not-started and in-route pickup, plus the latest ones
      //    (collected), so an older pending pickup is never cut off the list
      const getList = (status: string, limit: number) =>
        fetch(`${API_BASE}/api/pickups?status=${status}&limit=${limit}`, { headers })
          .then((r) => (r.ok ? r.json() : null))
          .catch(() => null)
      const [pendingRes, routeRes, recentRes] = await Promise.all([
        getList('PENDING', 500),
        getList('ASSIGNED_FOR_PICKUP', 500),
        getList('ALL', 150),
      ])
      const merged = new Map<number, any>()
      for (const res of [recentRes, pendingRes, routeRes]) {
        for (const p of res?.pickups || []) merged.set(p.id, p)
      }
      const listRes = recentRes || pendingRes || routeRes ? { pickups: Array.from(merged.values()) } : null

      if (listRes?.pickups) {
        setPickups(listRes.pickups)

        if (isFirstLoadRef.current) {
          const maxId = listRes.pickups.reduce(
            (max: number, p: any) => (p.id > max ? p.id : max),
            0
          )
          lastKnownIdRef.current = maxId
          isFirstLoadRef.current = false
        }
      }
      setLastSyncTime(new Date())
    } catch (err) {
      console.error('Fetch pickups error:', err)
    } finally {
      setLoading(false)
      if (showSpinner) setRefreshing(false)
    }
  }

  // Initial fetch (and again after the rider signs in)
  useEffect(() => {
    if (!riderToken) return
    fetchPickups(true)
  }, [riderToken])

  // ─── Live Alerts Polling Loop (Every 6 seconds) ───────────────────────────
  useEffect(() => {
    if (!isOnline || !riderToken) return

    const interval = setInterval(async () => {
      try {
        const sinceId = lastKnownIdRef.current
        const res = await fetch(`${API_BASE}/api/pickups/live-alerts?since_id=${sinceId}`, {
          headers: riderAuthHeaders(),
        })
          .then((r) => (r.ok ? r.json() : null))
          .catch(() => null)

        if (res && res.hasNew && res.newPickups?.length > 0) {
          const latestId = res.latestId || lastKnownIdRef.current
          lastKnownIdRef.current = Math.max(lastKnownIdRef.current, latestId)

          setPickups((prev) => {
            const existingIds = new Set(prev.map((p) => p.id))
            const fresh = res.newPickups.filter((p: any) => !existingIds.has(p.id))
            return [...fresh, ...prev]
          })

          notifyNewPickup(res.newPickups[0])
        } else if (res && res.latestId) {
          lastKnownIdRef.current = Math.max(lastKnownIdRef.current, res.latestId)
        }
        setLastSyncTime(new Date())
      } catch (e) {
        // silent
      }
    }, 6000)

    return () => clearInterval(interval)
  }, [isOnline, riderToken, notifyNewPickup])

  // ─── Installable app, Web Push background alerts, app updates ─────────────
  const pwa = useRiderPwa({
    apiBase: API_BASE,
    token: riderToken,
    alertsActive: isOnline,
    onPushReceived: () => fetchPickups(false),
  })
  const [setupOpen, setSetupOpen] = useState(false)
  const [setupCardHidden, setSetupCardHidden] = useState<boolean>(
    () => typeof window !== 'undefined' && sessionStorage.getItem('netpack_rider_setup_hidden') === 'true'
  )

  useEffect(() => {
    if (!pwa.updateReady) return
    toast('A new version of NetPack Rider is ready', {
      id: 'rider-sw-update',
      duration: Infinity,
      action: { label: 'Reload', onClick: pwa.applyUpdate },
    })
  }, [pwa.updateReady, pwa.applyUpdate])


  // ─── Copy Tracking Number ─────────────────────────────────────────────────
  const handleCopy = (text: string) => {
    navigator.clipboard.writeText(text)
    setCopiedTracking(text)
    toast.success(`Copied: ${text}`)
    setTimeout(() => setCopiedTracking(null), 2000)
  }

  // ─── Rider Auth Handlers ──────────────────────────────────────────────────
  const handleRiderLogin = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!loginIdentifier.trim() || !loginPassword) {
      toast.error('Please enter your Rider ID / Email and password.')
      return
    }

    setLoginLoading(true)
    try {
      const res = await fetch(`${API_BASE}/api/pickups/auth/login`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          identifier: loginIdentifier.trim(),
          password: loginPassword,
        }),
      })

      const data = await res.json()
      if (!res.ok) {
        throw new Error(data.detail || 'Login failed. Please check credentials.')
      }

      setRiderToken(data.token)
      setRiderUser(data.rider)
      localStorage.setItem('netpack_rider_token', data.token)
      localStorage.setItem('netpack_rider_user', JSON.stringify(data.rider))
      playSuccessChime()
      toast.success(`Welcome back, ${data.rider.name}! Rider portal active.`)
    } catch (err: any) {
      toast.error(err.message || 'Login failed')
    } finally {
      setLoginLoading(false)
    }
  }

  const handleRiderLogout = () => {
    // Stop background alerts to this phone (needs the token, so before clearing it)
    pwa.unregisterDevice(riderToken)
    setRiderToken(null)
    setRiderUser(null)
    localStorage.removeItem('netpack_rider_token')
    localStorage.removeItem('netpack_rider_user')
    toast.info('Signed out from Rider Portal.')
  }

  // ─── Status Transitions ───────────────────────────────────────────────────
  const handleStartRoute = async (pickup: any) => {
    try {
      const riderDisplayName = riderUser?.name || 'Field Rider'
      const riderPhone = riderUser?.phone || ''
      const riderId = riderUser?.id || null
      const res = await fetch(`${API_BASE}/api/pickups/${pickup.id}/status`, {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          ...(riderToken ? { Authorization: `Bearer ${riderToken}` } : {}),
        },
        body: JSON.stringify({
          status: 'ASSIGNED_FOR_PICKUP',
          riderName: riderDisplayName,
          riderPhone: riderPhone,
          riderId: riderId,
          riderNotes: `[${riderId || 'Rider'}]:${riderDisplayName} accepted the pickup and is heading to customer location`,
        }),
      }).then(async (r) => ({ ok: r.ok, body: await r.json().catch(() => ({})) }))

      if (!res.ok) {
        // e.g. another rider started this route first
        toast.error(res.body?.detail || 'Could not start this route.')
        fetchPickups()
        return
      }
      if (res.body?.pickup) {
        setPickups((prev) => prev.map((p) => (p.id === pickup.id ? res.body.pickup : p)))
        playSuccessChime()
        toast.success(`Route started for ${pickup.senderName}! Heading to pickup location.`)
        setActiveTab('assigned')
      }
    } catch (e) {
      toast.error('Failed to update route status')
    }
  }

  // ─── Open Weighing & Inspection Modal ──────────────────────────────────────
  const handleOpenWeighModal = (pickup: any) => {
    const st = (pickup.status || '').toUpperCase()
    if (pickup.shipmentId || ['SHIPMENT_CREATED', 'IN_TRANSIT', 'ARRIVED_AT_HUB', 'CARRIER_SCANNED', 'DELIVERED'].includes(st)) {
      toast.error('Shipment has already been created for this consignment. Box details and notes are locked from rider edits.')
      return
    }

    setSelectedPickup(pickup)
    setActualWeight(pickup.weight ? String(pickup.weight) : '')
    // User requirement: by default rider notes / warehouse memo should be empty
    setRiderNotes('')
    newPhotos.forEach((p) => URL.revokeObjectURL(p.previewUrl))
    setNewPhotos([])
    setSubmitStage('')

    const existingList: string[] = Array.isArray(pickup.weightProofImages) && pickup.weightProofImages.length > 0
      ? pickup.weightProofImages.filter(Boolean)
      : pickup.weightProofImageUrl
      ? String(pickup.weightProofImageUrl).split(',').map((u: string) => u.trim()).filter(Boolean)
      : []
    setExistingImages(existingList)

    if (pickup.boxes && pickup.boxes.length > 0) {
      setBoxes(
        pickup.boxes.map((b: any, i: number) => ({
          uid: nextLocalKey(),
          boxNo: String(i + 1),
          id: b.id,
          length: b.length || 30,
          breadth: b.breadth || 20,
          height: b.height || 20,
          weight: b.weight != null && b.weight !== '' ? String(Number(Number(b.weight).toFixed(2))) : (pickup.boxes.length === 1 && pickup.weight ? String(pickup.weight) : ''),
          quantity: b.quantity || 1,
        }))
      )
    } else {
      setBoxes([{ uid: nextLocalKey(), boxNo: '1', length: 30, breadth: 20, height: 20, weight: pickup.weight ? String(pickup.weight) : '', quantity: 1 }])
    }
    setIsWeighModalOpen(true)
  }

  // Client-side image compression: every photo is shrunk to a small JPEG so each
  // upload stays under the server's per-request size limit.
  const loadImage = (file: File): Promise<HTMLImageElement> =>
    new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file)
      const img = new Image()
      img.onload = () => {
        URL.revokeObjectURL(url)
        resolve(img)
      }
      img.onerror = () => {
        URL.revokeObjectURL(url)
        reject(new Error('Could not read photo'))
      }
      img.src = url
    })

  const encodeJpeg = (img: HTMLImageElement, maxDim: number, quality: number): Promise<Blob | null> => {
    let width = img.naturalWidth || img.width
    let height = img.naturalHeight || img.height
    if (width > maxDim || height > maxDim) {
      if (width > height) {
        height = Math.round((height * maxDim) / width)
        width = maxDim
      } else {
        width = Math.round((width * maxDim) / height)
        height = maxDim
      }
    }
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const ctx = canvas.getContext('2d')
    if (!ctx) return Promise.resolve(null)
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, width, height)
    ctx.drawImage(img, 0, 0, width, height)
    return new Promise((resolve) => canvas.toBlob((blob) => resolve(blob), 'image/jpeg', quality))
  }

  const compressImage = async (file: File): Promise<File> => {
    const isJpeg = /jpe?g$/i.test(file.type) || /\.jpe?g$/i.test(file.name)
    if (isJpeg && file.size <= 300 * 1024) return file // already small
    const img = await loadImage(file)
    const baseName = (file.name || 'photo').replace(/\.[^/.]+$/, '') || 'photo'
    // Try progressively smaller versions until it fits
    for (const [dim, q] of [[1600, 0.75], [1280, 0.7], [1024, 0.62], [800, 0.55]] as const) {
      const blob = await encodeJpeg(img, dim, q)
      if (blob && blob.size <= MAX_PHOTO_BYTES) {
        return new File([blob], `${baseName}.jpg`, { type: 'image/jpeg' })
      }
    }
    throw new Error('Photo is too large even after compression')
  }

  // Camera / gallery selection: compress one at a time, showing progress
  const handlePhotoCapture = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const input = e.target
    const rawFiles = input.files ? Array.from(input.files) : []
    input.value = ''
    if (rawFiles.length === 0) return

    setPhotoProcessing({ done: 0, total: rawFiles.length })
    const added: NewPhoto[] = []
    let failed = 0
    for (let i = 0; i < rawFiles.length; i++) {
      const f = rawFiles[i]
      let file: File | null = null
      try {
        file = await compressImage(f)
      } catch {
        // Browser couldn't decode it (e.g. some HEIC files): keep it only if it's small enough
        file = f.size <= MAX_PHOTO_BYTES ? f : null
      }
      if (file) {
        const photo = { key: nextLocalKey(), file, previewUrl: URL.createObjectURL(file) }
        added.push(photo)
        setNewPhotos((prev) => [...prev, photo])
      } else {
        failed++
      }
      setPhotoProcessing({ done: i + 1, total: rawFiles.length })
    }
    setPhotoProcessing(null)
    if (failed > 0) {
      toast.error(`${failed} photo${failed > 1 ? 's' : ''} could not be used. Please retake ${failed > 1 ? 'them' : 'it'} with the Camera button.`)
    } else if (added.length > 1) {
      toast.success(`${added.length} photos added`)
    }
  }

  const handleRemovePhoto = (key: string) => {
    setNewPhotos((prev) => {
      const gone = prev.find((p) => p.key === key)
      if (gone) URL.revokeObjectURL(gone.previewUrl)
      return prev.filter((p) => p.key !== key)
    })
  }

  // Box rows management
  const handleAddBox = () => {
    setBoxes((prev) => {
      // New box copies the last box's size: riders often have several identical cartons
      const last = prev[prev.length - 1]
      return [
        ...prev,
        {
          uid: nextLocalKey(),
          boxNo: nextFreeBoxNo(prev),
          length: last?.length ?? 30,
          breadth: last?.breadth ?? 20,
          height: last?.height ?? 20,
          weight: '',
          quantity: 1,
        },
      ]
    })
    setTimeout(() => boxListEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 50)
  }

  const handleRemoveBox = (idx: number) => {
    if (boxes.length <= 1) return
    setBoxes((prev) => {
      const next = prev.filter((_, i) => i !== idx)
      // Recalculate total if box weights are present
      const sumWt = next.reduce((acc, b) => acc + (parseFloat(String(b.weight)) || 0), 0)
      if (sumWt > 0) {
        setActualWeight(String(Number(sumWt.toFixed(2))))
      }
      return next
    })
  }

  const handleUpdateBox = (idx: number, field: keyof BoxItem, value: any) => {
    setBoxes((prev) => {
      const next = [...prev]
      next[idx] = { ...next[idx], [field]: value }

      // If box weight was entered, auto-sum total actual weight
      if (field === 'weight') {
        const sumWt = next.reduce((acc, b) => acc + (parseFloat(String(b.weight)) || 0), 0)
        if (sumWt > 0) {
          setActualWeight(String(Number(sumWt.toFixed(2))))
        }
      }
      return next
    })
  }

  // Computed Volumetric Weight for modal
  const computedVolumetricWeight = useMemo(() => {
    return boxes.reduce((sum, b) => {
      const l = parseFloat(String(b.length)) || 0
      const w = parseFloat(String(b.breadth)) || 0
      const h = parseFloat(String(b.height)) || 0
      const qty = parseInt(String(b.quantity)) || 1
      return sum + ((l * w * h) / 5000.0) * qty
    }, 0)
  }, [boxes])

  // Upload one photo; returns its URL, or null if the server is an older version
  // without the single-photo endpoint (then photos go with the final request).
  const uploadProofPhoto = async (pickupId: number, file: File): Promise<string | null> => {
    const fd = new FormData()
    fd.append('photo', file, file.name || 'photo.jpg')
    let lastErr: any = null
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const res = await fetch(`${API_BASE}/api/pickups/${pickupId}/proof-photo`, {
          method: 'POST',
          headers: { ...(riderToken ? { Authorization: `Bearer ${riderToken}` } : {}) },
          body: fd,
        })
        const json = await res.json().catch(() => ({}))
        if (res.ok && json?.url) return String(json.url)
        if (res.status === 405 || (res.status === 404 && json?.detail === 'Not Found')) return null
        if (res.status === 413) throw new Error('Photo is too large for the server.')
        if (res.status >= 400 && res.status < 500) throw new Error(json?.detail || `Photo upload failed (${res.status})`)
        lastErr = new Error(json?.detail || `Photo upload failed (${res.status})`)
      } catch (err: any) {
        if (err?.name !== 'TypeError') throw err
        lastErr = err
      }
      await new Promise((r) => setTimeout(r, 800 * (attempt + 1)))
    }
    throw lastErr || new Error('Photo upload failed')
  }

  // Submit Weigh & Pickup
  const handleSubmitWeigh = async () => {
    if (!selectedPickup) return
    if (photoProcessing) {
      toast.info('Please wait, photos are still being prepared.')
      return
    }
    const wt = parseFloat(actualWeight)
    if (isNaN(wt) || wt <= 0) {
      toast.error('Please enter a valid scale weight in kg.')
      return
    }
    const boxError = boxNoProblem(boxes)
    if (boxError) {
      toast.error(boxError)
      return
    }

    setSubmittingWeigh(true)
    try {
      // 1. Send new photos one at a time (each request stays small)
      const uploadedUrls: string[] = []
      const legacyFiles: File[] = []
      const pending = newPhotos
      for (let i = 0; i < pending.length; i++) {
        const photo = pending[i]
        if (photo.uploadedUrl) {
          uploadedUrls.push(photo.uploadedUrl)
          continue
        }
        if (legacyFiles.length > 0) {
          legacyFiles.push(photo.file)
          continue
        }
        setSubmitStage(`Uploading photo ${i + 1} of ${pending.length}...`)
        const url = await uploadProofPhoto(selectedPickup.id, photo.file)
        if (url) {
          uploadedUrls.push(url)
          setNewPhotos((prev) => prev.map((p) => (p.key === photo.key ? { ...p, uploadedUrl: url } : p)))
        } else {
          legacyFiles.push(photo.file)
        }
      }

      // 2. Save weight, boxes and notes
      setSubmitStage('Saving pickup...')
      const formData = new FormData()
      formData.append('actualWeight', String(wt))

      // Boxes left without a weight share what's left of the scale weight
      // (or the whole weight evenly if nothing is left), rounded to 0.01 kg
      // Saved in Box No order, so box 1 is the first box everywhere else
      const ordered = [...boxes].sort((a, b) => parseInt(String(a.boxNo), 10) - parseInt(String(b.boxNo), 10))
      const enteredWeights = ordered.map((b) => parseFloat(String(b.weight)) || 0)
      const emptyCount = enteredWeights.filter((w) => w <= 0).length
      const remaining = wt - enteredWeights.reduce((a, w) => a + w, 0)
      const fillWeight = Math.round(((emptyCount > 0 && remaining > 0 ? remaining / emptyCount : wt / ordered.length)) * 100) / 100
      const boxesPayload = ordered.map((b, idx) => ({
        id: b.id,
        length: parseFloat(String(b.length)) || 0,
        breadth: parseFloat(String(b.breadth)) || 0,
        height: parseFloat(String(b.height)) || 0,
        weight: enteredWeights[idx] > 0 ? enteredWeights[idx] : fillWeight,
        quantity: parseInt(String(b.quantity)) || 1,
        trackingNumber: `${selectedPickup.trackingNumber || 'BOX'}-${idx + 1}`,
      }))
      formData.append('boxesJson', JSON.stringify(boxesPayload))
      if (riderNotes.trim()) {
        formData.append('pickupNotes', riderNotes.trim())
      }
      if (riderUser?.name) {
        formData.append('pickedUpByName', riderUser.name)
      }
      if (riderUser?.id) {
        formData.append('pickedUpById', String(riderUser.id))
      }
      const keepImages = [...existingImages, ...uploadedUrls]
      // Always sent, so photos the rider deleted are really removed
      formData.append('existingImagesJson', JSON.stringify(keepImages))
      legacyFiles.forEach((file) => {
        formData.append('scaleImages', file)
      })

      const res = await fetch(`${API_BASE}/api/pickups/${selectedPickup.id}/pickup-and-weigh`, {
        method: 'POST',
        headers: {
          ...(riderToken ? { Authorization: `Bearer ${riderToken}` } : {}),
        },
        body: formData,
      })
      const resJson = await res.json().catch(() => ({}))

      if (res.ok && resJson?.pickup) {
        playSuccessChime()
        toast.success(
          `Cargo verified at ${wt} kg! Marked as PICKED UP and logged in warehouse tracking.`
        )
        setPickups((prev) => prev.map((p) => (p.id === selectedPickup.id ? resJson.pickup : p)))
        newPhotos.forEach((p) => URL.revokeObjectURL(p.previewUrl))
        setNewPhotos([])
        setIsWeighModalOpen(false)
        setActiveTab('picked_up')
        fetchPickups(false)
      } else if (res.status === 413) {
        toast.error('Photos are too large to send together. Please remove some and try again.')
      } else {
        toast.error(resJson?.detail || 'Failed to complete pickup verification')
      }
    } catch (err: any) {
      toast.error(friendlyNetworkError(err, 'Server error submitting pickup verification'))
    } finally {
      setSubmittingWeigh(false)
      setSubmitStage('')
    }
  }

  const handleOpenMaps = (address: string) => {
    if (!address) return
    if ((window as any).NetPackNative?.openMaps) {
      (window as any).NetPackNative.openMaps(address)
      return
    }
    window.open(`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(address)}`, '_blank')
  }

  const handleToggleStopStatus = async (pickupId: number, stopId: number, currentStatus: boolean) => {
    try {
      const newStatus = !currentStatus
      const token = riderToken || localStorage.getItem('netpack_rider_token') || ''
      const res = await fetch(`${API_BASE}/api/pickups/${pickupId}/stops/${stopId}/status`, {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { 'Authorization': `Bearer ${token}` } : {})
        },
        body: JSON.stringify({ isPickedUp: newStatus })
      })
      if (!res.ok) {
        const errJson = await res.json().catch(() => ({}))
        throw new Error(errJson.detail || 'Failed to update stop status')
      }
      toast.success(newStatus ? 'Stop marked as collected' : 'Stop marked as pending')
      setPickups(prev => prev.map(p => {
        if (p.id !== pickupId) return p
        const updatedLocations = (p.pickupLocations || []).map((loc: any) => {
          if (loc.id === stopId) {
            return { ...loc, isPickedUp: newStatus, pickedUpAt: newStatus ? new Date().toISOString() : null }
          }
          return loc
        })
        const allDone = updatedLocations.length > 0 && updatedLocations.every((l: any) => l.isPickedUp)
        return {
          ...p,
          status: allDone ? 'PICKED_UP' : p.status,
          pickupLocations: updatedLocations
        }
      }))
    } catch (err: any) {
      toast.error(err.message || 'Failed to update stop status')
    }
  }

  // Server times are UTC without a "Z"; read them as UTC so they show in local time
  const serverTime = (t: any) => {
    if (!t) return NaN
    const str = String(t)
    return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(str) ? str : `${str}Z`).getTime()
  }

  // ─── Whose pickup is it ─────────────────────────────────────────────────────
  const isMine = (p: any) => riderUser?.id != null && p.pickedUpBy != null && String(p.pickedUpBy) === String(riderUser.id)
  const isCollected = (p: any) =>
    ['PICKED_UP', 'PACKED', 'SHIPMENT_CREATED', 'IN_TRANSIT', 'ARRIVED_AT_HUB', 'CARRIER_SCANNED', 'DELIVERED'].includes(
      (p.status || '').toUpperCase()
    ) ||
    !!p.weightProofImageUrl ||
    !!p.shipmentId

  // ─── Filtered Pickups (Recent First) ────────────────────────────────────────
  const filteredPickups = useMemo(() => {
    const list = pickups.filter((p) => {
      const st = (p.status || '').toUpperCase()
      const isPickedUp =
        ['PICKED_UP', 'PACKED', 'SHIPMENT_CREATED', 'IN_TRANSIT', 'ARRIVED_AT_HUB', 'CARRIER_SCANNED', 'DELIVERED'].includes(st) ||
        !!p.weightProofImageUrl ||
        !!p.shipmentId

      const isAssigned = st === 'ASSIGNED_FOR_PICKUP' && !isPickedUp && !!p.pickedUpBy
      // Not started by anyone (a route with no rider recorded counts as not started)
      const isPending = !isPickedUp && !isAssigned
      const mine = isMine(p)

      if (activeTab === 'pending' && !isPending) return false
      // In Route: only routes I started
      if (activeTab === 'assigned' && !(isAssigned && mine)) return false
      // All: every rider's collected pickups
      if (activeTab === 'all' && !isPickedUp) return false
      if (activeTab === 'picked_up') {
        // Completed: only pickups I collected
        if (!isPickedUp || !mine) return false
        if (collectedFilter === '24h') {
          const pTime = p.pickedUpAt || p.updatedAt || p.createdAt
          if (pTime) {
            const ms = serverTime(pTime)
            if (!isNaN(ms) && Date.now() - ms > 24 * 60 * 60 * 1000) return false
          }
        }
      }

      if (searchQuery.trim()) {
        const q = searchQuery.toLowerCase()
        const matchTr = p.trackingNumber?.toLowerCase().includes(q)
        const matchSender = p.senderName?.toLowerCase().includes(q)
        const matchPhone = (p.pickupPhone || p.senderPhone)?.toLowerCase().includes(q)
        const matchAddr = (p.pickupAddress || p.senderAddress)?.toLowerCase().includes(q)
        const matchComm = p.commodity?.toLowerCase().includes(q)
        if (!matchTr && !matchSender && !matchPhone && !matchAddr && !matchComm) return false
      }
      return true
    })

    // Sort strictly descending: most recent pickup on top
    return list.sort((a, b) => {
      const timeA = a.createdAt ? new Date(a.createdAt).getTime() : (a.id || 0)
      const timeB = b.createdAt ? new Date(b.createdAt).getTime() : (b.id || 0)
      return timeB - timeA
    })
  }, [pickups, activeTab, searchQuery, collectedFilter, riderUser])

  const pendingCount = useMemo(() => {
    return pickups.filter((p) => !isCollected(p) && !(p.status === 'ASSIGNED_FOR_PICKUP' && p.pickedUpBy)).length
  }, [pickups])

  // In Route card: only my started routes
  const assignedCount = useMemo(() => {
    return pickups.filter((p) => p.status === 'ASSIGNED_FOR_PICKUP' && !isCollected(p) && isMine(p)).length
  }, [pickups, riderUser])

  // Collected Today card: what I collected in the last 24 hours
  const myToday = useMemo(() => {
    const dayAgo = Date.now() - 24 * 60 * 60 * 1000
    const list = pickups.filter((p) => isCollected(p) && isMine(p) && p.pickedUpAt && serverTime(p.pickedUpAt) >= dayAgo)
    return { count: list.length, weight: Math.round(list.reduce((t, p) => t + (Number(p.weight) || 0), 0) * 100) / 100 }
  }, [pickups, riderUser])

  // ─── Rider Login Screen (When unauthenticated) ─────────────────────────────
  if (!riderToken) {
    return (
      <div className='flex-1 flex flex-col min-h-screen overflow-y-auto no-scrollbar bg-[#0D1B2A] sm:bg-[#E2E8F0] dark:bg-[#0B131F] text-foreground font-sans'>
        <div className='w-full max-w-md landscape:max-w-4xl mx-auto min-h-screen flex flex-col relative bg-[#F1F4F8] dark:bg-[#0B131F] shadow-2xl'>
          {/* Brand panel matching netpackpwa ui */}
          <div
            className='bg-[#0D1B2A] px-6 pb-12 relative overflow-hidden shrink-0'
            style={{ paddingTop: 'max(36px, env(safe-area-inset-top, 36px))' }}
          >
          {/* Route motif SVG */}
          <svg className='absolute inset-0 w-full h-full' viewBox='0 0 430 280' fill='none' preserveAspectRatio='none'>
            <path
              d='M-30 230 C 70 150, 150 260, 240 170 S 400 50, 470 -10'
              stroke='#3B82F6'
              strokeOpacity='0.35'
              strokeWidth='1.5'
              strokeDasharray='1 9'
              strokeLinecap='round'
            />
            <circle cx='240' cy='170' r='3' fill='#60A5FA' fillOpacity='0.6' />
          </svg>
          <style>{`
            @keyframes floatBubbleA {
              0%, 100% { transform: translate(0, 0); }
              50% { transform: translate(-8px, 10px); }
            }
            @keyframes floatBubbleB {
              0%, 100% { transform: translate(0, 0); }
              50% { transform: translate(7px, -8px); }
            }
          `}</style>
          <div
            className='absolute top-8 right-6 w-24 h-24 rounded-full bg-blue-500/15 blur-[2px]'
            style={{ animation: 'floatBubbleA 6s ease-in-out infinite' }}
          />
          <div
            className='absolute top-16 left-24 w-14 h-14 rounded-full bg-blue-500/10 blur-[1px]'
            style={{ animation: 'floatBubbleB 5s ease-in-out infinite' }}
          />

          <div className='relative flex items-start justify-between'>
            <div>
              <h1
                style={{ fontFamily: 'Georgia, "Times New Roman", serif', letterSpacing: '0.14em' }}
                className='text-white text-2xl font-bold mb-1 select-none'
              >
                NETPACK
              </h1>
              <div className='inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-blue-500/20 border border-blue-400/30 text-blue-300 text-[10px] font-semibold mb-3'>
                <Bike className='h-3 w-3' />
                <span>RIDER DISPATCH PORTAL</span>
              </div>
              <p className='text-white/80 text-[13px] leading-relaxed max-w-[280px]'>
                Sign in to manage assigned customer pickups, Kathmandu routes, and digital scale weights.
              </p>
            </div>
            <div className='pt-1'>
              <ThemeSwitch />
            </div>
          </div>
        </div>

        {/* Form sheet matching netpackpwa ui */}
        <div className='flex-1 bg-[#F1F4F8] dark:bg-[#0B131F] rounded-t-[28px] -mt-5 px-5 pt-6 pb-10 relative'>
          <div className='max-w-[430px] mx-auto space-y-4'>
            <div className='bg-white dark:bg-[#152238] rounded-2xl border border-gray-200/80 dark:border-slate-800 p-5 shadow-sm space-y-4'>
              <div className='flex items-center gap-2 pb-2 border-b border-gray-100 dark:border-slate-800'>
                <div className='w-8 h-8 rounded-xl bg-blue-50 dark:bg-blue-950/40 text-blue-600 dark:text-blue-400 flex items-center justify-center'>
                  <Bike className='h-4 w-4' />
                </div>
                <div>
                  <h2 style={{ fontFamily: 'Jost, sans-serif' }} className='text-base font-bold text-[#0D1B2A] dark:text-white leading-tight'>
                    Rider Authentication
                  </h2>
                  <p className='text-[11px] text-muted-foreground'>Enter your registered driver ID or email</p>
                </div>
              </div>

              <form onSubmit={handleRiderLogin} className='space-y-4 pt-1'>
                <div>
                  <label className='block text-[12px] font-semibold text-[#0D1B2A] dark:text-gray-200 mb-1.5'>
                    Rider ID / Email / Phone <span className='text-red-500'>*</span>
                  </label>
                  <div className='relative'>
                    <User className='h-4 w-4 absolute left-3.5 top-1/2 -translate-y-1/2 text-muted-foreground' />
                    <Input
                      type='text'
                      placeholder='e.g. driver@netpack.com or rider-01'
                      value={loginIdentifier}
                      onChange={(e) => setLoginIdentifier(e.target.value)}
                      className='pl-10 h-11 text-xs rounded-xl bg-background text-foreground'
                      autoComplete='username'
                      required
                    />
                  </div>
                </div>

                <div>
                  <label className='block text-[12px] font-semibold text-[#0D1B2A] dark:text-gray-200 mb-1.5'>
                    Password / Security PIN <span className='text-red-500'>*</span>
                  </label>
                  <div className='relative'>
                    <Lock className='h-4 w-4 absolute left-3.5 top-1/2 -translate-y-1/2 text-muted-foreground' />
                    <Input
                      type={showLoginPassword ? 'text' : 'password'}
                      placeholder='Enter your security password'
                      value={loginPassword}
                      onChange={(e) => setLoginPassword(e.target.value)}
                      className='pl-10 pr-10 h-11 text-xs font-mono rounded-xl bg-background text-foreground'
                      autoComplete='current-password'
                      required
                    />
                    <button
                      type='button'
                      onClick={() => setShowLoginPassword(!showLoginPassword)}
                      className='absolute right-3.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground cursor-pointer'
                      tabIndex={-1}
                    >
                      {showLoginPassword ? <EyeOff className='h-4 w-4' /> : <Eye className='h-4 w-4' />}
                    </button>
                  </div>
                </div>

                <button
                  type='submit'
                  disabled={loginLoading || !loginIdentifier || !loginPassword}
                  style={{ fontFamily: 'Jost, sans-serif' }}
                  className='w-full bg-[#2563EB] disabled:bg-gray-300 dark:disabled:bg-slate-800 disabled:shadow-none hover:bg-[#1D4ED8] text-white font-600 text-sm py-3.5 rounded-xl active:opacity-90 shadow-md shadow-blue-200 dark:shadow-none transition-all flex items-center justify-center gap-2 cursor-pointer mt-2'
                >
                  {loginLoading ? (
                    <>
                      <RefreshCw className='h-4 w-4 animate-spin' />
                      <span>Authenticating...</span>
                    </>
                  ) : (
                    <>
                      <Bike className='h-4 w-4' />
                      <span>Sign In to Rider Portal</span>
                    </>
                  )}
                </button>
              </form>
            </div>

            <p className='text-center text-[11px] text-muted-foreground leading-relaxed px-4 pt-3'>
              NetPack Field Operations • Kathmandu Central Hub Teku
            </p>
          </div>
        </div>
        </div>
      </div>
    )
  }

  return (
    <div className='min-h-screen bg-[#0D1B2A] sm:bg-[#E2E8F0] flex justify-center text-foreground font-sans selection:bg-blue-100 selection:text-blue-900'>
      <ModernFloatingNotificationBanner
        notification={modernPickupAlert}
        onDismiss={() => setModernPickupAlert(null)}
      />
      {/* 🚀 In-App Version Update Modal Popup */}
      {/* APK update prompt: only inside the old Android WebView app. The PWA updates itself. */}
      {updateAvailable && !remindLaterUpdate && hasNativeBridge() && (
        <div className="fixed inset-0 z-[120] flex items-center justify-center p-4 bg-slate-950/75 backdrop-blur-xs animate-in fade-in duration-200">
          <div className="w-full max-w-[340px] bg-[#112233] text-white rounded-3xl p-6 shadow-2xl border border-blue-900/40 text-center space-y-4 animate-in zoom-in-95 duration-200">
            <div className="w-16 h-16 mx-auto rounded-2xl bg-gradient-to-tr from-amber-500 to-orange-600 flex items-center justify-center text-white shadow-xl shadow-amber-500/25">
              <Sparkles className="w-8 h-8 animate-pulse" />
            </div>
            <div className="space-y-1.5">
              <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-[11px] font-bold bg-amber-500/15 text-amber-300 border border-amber-500/30">
                <span className="w-2 h-2 rounded-full bg-amber-400 animate-ping" />
                <span>Rider v{updateAvailable} Available</span>
              </div>
              <h3 className="text-lg font-black tracking-tight pt-1">
                New Update Available
              </h3>
              <p className="text-xs text-slate-300 leading-relaxed">
                A new version of the NetPack Rider app is ready. Update now for improved pickup sync and camera speed.
              </p>
            </div>
            <div className="pt-2 flex flex-col gap-2">
              <button
                onClick={() => {
                  try {
                    if ('caches' in window) {
                      caches.keys().then((names) => names.forEach((name) => caches.delete(name)))
                    }
                  } catch {}
                  window.location.reload()
                }}
                className="w-full py-3 px-4 rounded-xl bg-gradient-to-r from-amber-500 to-orange-600 hover:from-amber-600 hover:to-orange-700 text-white font-bold text-xs tracking-wider uppercase shadow-lg shadow-orange-500/30 active:scale-98 transition-all cursor-pointer"
              >
                Update Now
              </button>
              <button
                onClick={() => {
                  setRemindLaterUpdate(true)
                  try {
                    sessionStorage.setItem('netpack_rider_dismiss_update_prompt', 'true')
                  } catch {}
                }}
                className="w-full py-2.5 px-4 rounded-xl text-xs font-semibold text-slate-400 hover:text-white hover:bg-white/5 transition-all cursor-pointer"
              >
                Remind Me Later
              </button>
            </div>
          </div>
        </div>
      )}
      <div className='w-full max-w-md landscape:max-w-4xl min-h-screen flex flex-col relative bg-[#F1F4F8] dark:bg-[#0B131F] shadow-2xl pb-24 select-none mx-auto'>
        {/* ─── Sticky Top App Bar (Curved Gradient Header) ────────────────── */}
        <header
          className='sticky top-0 z-40 bg-gradient-to-b from-[#0D1B2A] to-[#152A40] text-white px-4 pb-3 rounded-b-[20px] shadow-lg shadow-black/20'
          style={{ paddingTop: 'max(14px, env(safe-area-inset-top, 14px))' }}
        >
        <div className='max-w-md landscape:max-w-4xl mx-auto flex items-center justify-between gap-2'>
          {/* Logo & Online Status */}
          <div className='flex items-center gap-2.5 min-w-0'>
            <div className='relative shrink-0'>
              <img
                src='/images/netpack-rider-icon-192.png'
                alt='Netpack Rider'
                className='h-8 w-8 rounded-xl object-contain bg-white p-0.5 border border-white/20 shadow-xs'
              />
              {isOnline && (
                <span className='absolute -top-1 -right-1 flex h-2.5 w-2.5'>
                  <span className='animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75'></span>
                  <span className='relative inline-flex rounded-full h-2.5 w-2.5 bg-emerald-500'></span>
                </span>
              )}
            </div>
            <div className='min-w-0'>
              <div className='flex items-center gap-1.5'>
                <span style={{ fontFamily: 'Jost, sans-serif' }} className='text-sm font-700 tracking-tight text-white truncate max-w-[125px] sm:max-w-[170px] leading-tight block'>
                  {riderUser?.name || 'Netpack Rider'}
                </span>
                <span
                  className={`text-[9px] px-1.5 py-0.2 rounded-full font-bold uppercase tracking-wider shrink-0 ${
                    isOnline
                      ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
                      : 'bg-white/10 text-white/50 border border-white/10'
                  }`}
                >
                  {isOnline ? 'ONLINE' : 'OFFLINE'}
                </span>
              </div>
              <p className='text-[10px] text-white/60 flex items-center gap-1 leading-tight mt-0.5 font-mono truncate'>
                <span>ID: {riderUser?.username || riderUser?.phone || `R-${riderUser?.id}`}</span>
                <span>•</span>
                <span>Sync {lastSyncTime.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
              </p>
            </div>
          </div>

          {/* Quick Action Controls (Install button completely removed from top header) */}
          <div className='flex items-center gap-1.5 shrink-0'>
            {/* Theme Switcher */}
            <ThemeSwitch />

            {/* Audio Toggle */}
            <button
              onClick={() => toggleSound(!soundEnabled)}
              className={`w-8 h-8 rounded-xl flex items-center justify-center transition-all cursor-pointer ${
                soundEnabled
                  ? 'bg-white/20 text-white border border-white/30'
                  : 'bg-white/10 text-white/60 hover:text-white'
              }`}
              title={soundEnabled ? 'Mute Alert Chime' : 'Enable Alert Chime'}
            >
              {soundEnabled ? <Volume2 className='h-4 w-4' /> : <VolumeX className='h-4 w-4' />}
            </button>

            {/* App & Alerts settings */}
            <button
              onClick={() => setSetupOpen(true)}
              className='relative w-8 h-8 rounded-xl bg-white/10 hover:bg-white/20 text-white/80 hover:text-white flex items-center justify-center transition-all cursor-pointer'
              title='App & Alerts'
              aria-label='App and alert settings'
            >
              <Bell className='h-3.5 w-3.5' />
              {pwa.pushStatus === 'off' && (
                <span className='absolute top-1 right-1 h-2 w-2 rounded-full bg-amber-400' />
              )}
            </button>

            {/* Refresh */}
            <button
              onClick={() => fetchPickups(true)}
              disabled={refreshing}
              className='w-8 h-8 rounded-xl bg-white/10 hover:bg-white/20 text-white/80 hover:text-white flex items-center justify-center transition-all cursor-pointer'
              title='Refresh Assigned Pickups'
            >
              <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin text-white' : ''}`} />
            </button>

            {/* Sign Out Button */}
            <button
              onClick={handleRiderLogout}
              className='w-8 h-8 rounded-xl bg-white/10 hover:bg-red-500/30 active:scale-95 text-white/80 hover:text-red-300 flex items-center justify-center transition-all cursor-pointer'
              title='Sign Out Rider'
            >
              <LogOut className='h-3.5 w-3.5' />
            </button>
          </div>
        </div>
      </header>

      {/* ─── Main Content Container ────────────────────────────────────────── */}
      <main className='max-w-md landscape:max-w-4xl mx-auto w-full px-3.5 pt-3 space-y-3'>

        {/* Install / alerts setup reminder */}
        {!setupCardHidden && riderSetupIncomplete(pwa) && (
          <RiderAppSetup
            pwa={pwa}
            alertsActive={isOnline}
            variant='card'
            onDismiss={() => {
              setSetupCardHidden(true)
              sessionStorage.setItem('netpack_rider_setup_hidden', 'true')
            }}
          />
        )}

        {/* New Arrival Banner if active */}
        {newPickupAlert && (
          <div className='p-3 bg-card border-2 border-emerald-500 rounded-xl flex items-center justify-between gap-3 shadow-xl animate-in slide-in-from-top-2'>
            <div className='flex items-center gap-2.5 min-w-0'>
              <div className='p-2 bg-emerald-500 text-white rounded-lg shrink-0 animate-bounce'>
                <Truck className='h-4 w-4' />
              </div>
              <div className='min-w-0 text-xs'>
                <div className='font-bold text-emerald-600 dark:text-emerald-400 truncate'>
                  NEW PICKUP: {newPickupAlert.senderName}
                </div>
                <div className='text-muted-foreground truncate text-[11px]'>
                  {newPickupAlert.pickupAddress || newPickupAlert.senderAddress}
                </div>
              </div>
            </div>
            <div className='flex items-center gap-1.5 shrink-0'>
              <Button
                size='sm'
                className='bg-emerald-600 hover:bg-emerald-500 text-white font-bold text-xs h-7 px-3'
                onClick={() => {
                  handleStartRoute(newPickupAlert)
                  setNewPickupAlert(null)
                }}
              >
                Accept
              </Button>
              <Button
                variant='ghost'
                size='icon'
                className='h-7 w-7 text-muted-foreground hover:text-foreground'
                onClick={() => setNewPickupAlert(null)}
              >
                <X className='h-3.5 w-3.5' />
              </Button>
            </div>
          </div>
        )}

        {/* ─── Metric Stats Chips (Customer PWA Style) ────────────────────── */}
        <div className='grid grid-cols-3 gap-2.5'>
          <div
            className={`p-3 rounded-2xl border text-center transition-all active:scale-98 cursor-pointer ${
              activeTab === 'pending'
                ? 'bg-amber-500/10 border-amber-500/80 shadow-xs'
                : 'bg-white dark:bg-[#152238] border-gray-100 dark:border-slate-800 shadow-2xs hover:border-gray-200'
            }`}
            onClick={() => setActiveTab('pending')}
          >
            <div className='text-[10px] font-bold uppercase tracking-wider text-amber-600 dark:text-amber-400 flex items-center justify-center gap-1'>
              <span className='h-1.5 w-1.5 rounded-full bg-amber-500 animate-pulse'></span>
              Pending
            </div>
            <div style={{ fontFamily: 'Jost, sans-serif' }} className='text-2xl font-800 text-[#0D1B2A] dark:text-white mt-0.5 leading-none'>
              {pendingCount}
            </div>
            <div className='text-[10px] text-gray-400 mt-1 font-medium'>Need Pickup</div>
          </div>

          <div
            className={`p-3 rounded-2xl border text-center transition-all active:scale-98 cursor-pointer ${
              activeTab === 'assigned'
                ? 'bg-blue-500/10 border-blue-500/80 shadow-xs'
                : 'bg-white dark:bg-[#152238] border-gray-100 dark:border-slate-800 shadow-2xs hover:border-gray-200'
            }`}
            onClick={() => setActiveTab('assigned')}
          >
            <div className='text-[10px] font-bold uppercase tracking-wider text-blue-600 dark:text-blue-400'>In Route</div>
            <div style={{ fontFamily: 'Jost, sans-serif' }} className='text-2xl font-800 text-[#0D1B2A] dark:text-white mt-0.5 leading-none'>
              {assignedCount}
            </div>
            <div className='text-[10px] text-gray-400 mt-1 font-medium'>Assigned</div>
          </div>

          <div
            className={`p-3 rounded-2xl border text-center transition-all active:scale-98 cursor-pointer ${
              activeTab === 'picked_up'
                ? 'bg-emerald-500/10 border-emerald-500/80 shadow-xs'
                : 'bg-white dark:bg-[#152238] border-gray-100 dark:border-slate-800 shadow-2xs hover:border-gray-200'
            }`}
            onClick={() => setActiveTab('picked_up')}
          >
            <div className='text-[10px] font-bold uppercase tracking-wider text-emerald-600 dark:text-emerald-400'>Collected Today</div>
            <div style={{ fontFamily: 'Jost, sans-serif' }} className='text-2xl font-800 text-emerald-600 dark:text-emerald-400 mt-0.5 leading-none'>
              {myToday.count}
            </div>
            <div className='text-[10px] text-gray-400 mt-1 font-medium'>
              {myToday.weight ? `${myToday.weight} kg` : 'Last 24h'}
            </div>
          </div>
        </div>

        {/* ─── Search & Tab Filters ──────────────────────────────────────── */}
        <div className='space-y-2 pt-1'>
          <div className='relative bg-white dark:bg-[#152238] rounded-2xl border border-gray-200/90 dark:border-slate-800 shadow-2xs p-1 flex items-center'>
            <Search className='h-4 w-4 text-gray-400 ml-2.5 shrink-0' />
            <input
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder='Search sender, phone, area, tracking...'
              className='flex-1 pl-2 pr-2 bg-transparent text-xs text-[#0D1B2A] dark:text-white placeholder-gray-400 outline-none h-8 font-sans'
            />
            {searchQuery && (
              <button
                onClick={() => setSearchQuery('')}
                className='text-gray-400 hover:text-gray-600 p-1.5 mr-1 cursor-pointer'
              >
                <X className='h-3.5 w-3.5' />
              </button>
            )}
          </div>

          {/* Filter Pills */}
          <div className='flex items-center gap-1.5 overflow-x-auto no-scrollbar py-0.5'>
            <button
              onClick={() => setActiveTab('pending')}
              className={`px-3.5 py-1.5 rounded-full text-xs font-semibold shrink-0 transition-all cursor-pointer flex items-center gap-1.5 ${
                activeTab === 'pending'
                  ? 'bg-[#0D1B2A] text-white shadow-xs'
                  : 'bg-white dark:bg-[#152238] text-gray-500 hover:text-gray-800 dark:text-gray-400 border border-gray-200/70 dark:border-slate-800'
              }`}
            >
              <span>Pending Pickups</span>
              <span className={`px-1.5 py-0.2 rounded-full text-[10px] font-bold ${activeTab === 'pending' ? 'bg-white/20 text-white' : 'bg-gray-100 text-gray-600'}`}>
                {pendingCount}
              </span>
            </button>

            <button
              onClick={() => setActiveTab('assigned')}
              className={`px-3.5 py-1.5 rounded-full text-xs font-semibold shrink-0 transition-all cursor-pointer flex items-center gap-1.5 ${
                activeTab === 'assigned'
                  ? 'bg-blue-600 text-white shadow-xs'
                  : 'bg-white dark:bg-[#152238] text-gray-500 hover:text-gray-800 dark:text-gray-400 border border-gray-200/70 dark:border-slate-800'
              }`}
            >
              <span>In Route</span>
              {assignedCount > 0 && (
                <span className='px-1.5 py-0.2 rounded-full text-[10px] bg-white/20 font-bold'>
                  {assignedCount}
                </span>
              )}
            </button>

            <button
              onClick={() => setActiveTab('picked_up')}
              className={`px-3.5 py-1.5 rounded-full text-xs font-semibold shrink-0 transition-all cursor-pointer flex items-center gap-1.5 ${
                activeTab === 'picked_up'
                  ? 'bg-emerald-600 text-white shadow-xs'
                  : 'bg-white dark:bg-[#152238] text-gray-500 hover:text-gray-800 dark:text-gray-400 border border-gray-200/70 dark:border-slate-800'
              }`}
            >
              <span>Completed</span>
            </button>

            <button
              onClick={() => setActiveTab('all')}
              className={`px-3.5 py-1.5 rounded-full text-xs font-semibold shrink-0 transition-all cursor-pointer ${
                activeTab === 'all'
                  ? 'bg-[#0D1B2A] text-white shadow-xs'
                  : 'bg-white dark:bg-[#152238] text-gray-500 hover:text-gray-800 dark:text-gray-400 border border-gray-200/70 dark:border-slate-800'
              }`}
            >
              All
            </button>
          </div>
        </div>

        {/* ─── Pickup Cards List ─────────────────────────────────────────── */}
        {loading ? (
          <div className='space-y-3 pt-4'>
            {[1, 2, 3].map((i) => (
              <div
                key={i}
                className='h-36 rounded-2xl bg-card/60 border border-border animate-pulse'
              />
            ))}
          </div>
        ) : filteredPickups.length === 0 ? (
          <div className='text-center py-12 px-4 rounded-2xl border border-dashed border-border bg-card/40'>
            <div className='p-3.5 bg-muted text-muted-foreground rounded-full w-fit mx-auto mb-3'>
              <CheckCircle2 className='h-8 w-8 text-emerald-500' />
            </div>
            <h3 className='text-base font-bold text-foreground'>No Pickups in this Filter</h3>
            <p className='text-xs text-muted-foreground mt-1 max-w-sm mx-auto'>
              {activeTab === 'pending'
                ? 'All pending customer pickups have been accepted or completed! You will hear a chime when a new pickup arrives.'
                : 'No consignments match your current search or tab filter.'}
            </p>
            {activeTab !== 'pending' && (
              <Button
                size='sm'
                variant='outline'
                className='mt-3 text-xs border-border bg-card text-foreground'
                onClick={() => setActiveTab('pending')}
              >
                Go to Pending Pickups
              </Button>
            )}
          </div>
        ) : (
          <div className='space-y-3'>
            {activeTab === 'picked_up' && (
              <div className='flex items-center justify-between bg-white dark:bg-[#152238] px-3.5 py-2 rounded-2xl border border-gray-100 dark:border-slate-800 shadow-2xs'>
                <span className='text-xs font-semibold text-muted-foreground'>Collected Duration:</span>
                <div className='flex gap-1.5'>
                  <button
                    type='button'
                    onClick={() => setCollectedFilter('24h')}
                    className={`px-3 py-1 rounded-xl text-xs font-bold transition-all cursor-pointer ${
                      collectedFilter === '24h'
                        ? 'bg-emerald-600 text-white shadow-xs'
                        : 'bg-muted text-muted-foreground hover:text-foreground'
                    }`}
                  >
                    Today (24h)
                  </button>
                  <button
                    type='button'
                    onClick={() => setCollectedFilter('all')}
                    className={`px-3 py-1 rounded-xl text-xs font-bold transition-all cursor-pointer ${
                      collectedFilter === 'all'
                        ? 'bg-emerald-600 text-white shadow-xs'
                        : 'bg-muted text-muted-foreground hover:text-foreground'
                    }`}
                  >
                    All Time
                  </button>
                </div>
              </div>
            )}
            <div className='grid grid-cols-1 landscape:grid-cols-2 gap-3'>
            {filteredPickups.map((p) => {
              const isDone =
                ['PICKED_UP', 'PACKED', 'SHIPMENT_CREATED', 'IN_TRANSIT', 'ARRIVED_AT_HUB', 'CARRIER_SCANNED', 'DELIVERED'].includes(
                  (p.status || '').toUpperCase()
                ) ||
                !!p.weightProofImageUrl ||
                !!p.shipmentId

              const isInRoute = p.status === 'ASSIGNED_FOR_PICKUP' && !isDone

              // Combine all available sender address details when pickup location is not explicitly set
              const combinedSenderAddress = [
                p.senderAddressLine1,
                p.senderAddressLine2,
                p.senderLocation,
                p.senderCity,
                p.senderCountry,
                p.senderPostcode,
              ]
                .map((s) => (typeof s === 'string' ? s.trim() : ''))
                .filter(Boolean)
                .filter((val, idx, arr) => arr.indexOf(val) === idx)
                .join(', ')

              const addressToNavigate =
                p.pickupAddress &&
                p.pickupAddress.trim() &&
                p.pickupAddress !== 'Address upon request'
                  ? p.pickupAddress
                  : combinedSenderAddress || p.senderAddress || 'Kathmandu, Nepal'

              const phoneToCall = p.pickupPhone || p.senderPhone

              return (
                <Card
                  key={p.id}
                  className={`bg-card border transition-all rounded-2xl overflow-hidden shadow-xs ${
                    isDone
                      ? 'border-border/80 opacity-90'
                      : isInRoute
                      ? 'border-sky-500/80 shadow-sky-500/10'
                      : 'border-border hover:border-amber-500/60'
                  }`}
                >
                  <CardHeader className='p-3.5 pb-2'>
                    <div className='flex items-start justify-between gap-2'>
                      {/* Tracking & Time */}
                      <div className='space-y-1 min-w-0 flex-1'>
                        <div className='flex items-center gap-1.5'>
                          <span
                            className='font-mono text-xs font-black tracking-wider text-primary cursor-pointer hover:underline flex items-center gap-1'
                            onClick={() => handleCopy(p.trackingNumber)}
                          >
                            {p.trackingNumber}
                            {copiedTracking === p.trackingNumber ? (
                              <Check className='h-3 w-3 text-emerald-500' />
                            ) : (
                              <Copy className='h-3 w-3 text-muted-foreground' />
                            )}
                          </span>
                          {p.hawbNumber && (
                            <Badge variant='outline' className='text-[9px] px-1 py-0 border-border text-muted-foreground'>
                              HAWB: {p.hawbNumber}
                            </Badge>
                          )}
                        </div>

                        {/* Customer / Sender Name */}
                        <div
                          className='text-base font-extrabold text-foreground leading-tight flex items-center gap-1.5 truncate'
                          style={{ fontFamily: 'Jost, sans-serif' }}
                        >
                          {p.senderName || 'Customer Sender'}
                        </div>

                        {/* Recipient / Consignee ("To: Name (Destination)") */}
                        {(p.receiverName || p.receiverCountry) && (
                          <div className='text-xs text-muted-foreground flex items-center flex-wrap gap-1 font-medium'>
                            <span className='font-semibold text-muted-foreground'>To:</span>
                            <span className='font-bold text-foreground'>{p.receiverName || 'Consignee'}</span>
                            {(p.receiverCountry || p.receiverCity) && (
                              <span className='text-muted-foreground text-[11px]'>
                                ({[p.receiverCity, p.receiverCountry].filter(Boolean).join(', ')})
                              </span>
                            )}
                          </div>
                        )}
                      </div>

                      {/* Status Badge */}
                      <div className='flex flex-col items-end gap-1 shrink-0'>
                        {isDone ? (
                          <>
                            <Badge className='bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/30 text-[10px] font-bold px-2 py-0.5'>
                              <CheckCircle2 className='h-3 w-3 mr-1' />
                              Picked Up
                            </Badge>
                            {p.pickedUpAt && (
                              <span className='text-[10px] text-muted-foreground'>
                                {new Date(serverTime(p.pickedUpAt)).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })}
                              </span>
                            )}
                            {activeTab === 'all' && p.riderName && (
                              <span className='text-[10px] text-muted-foreground'>{isMine(p) ? 'by you' : `by ${p.riderName}`}</span>
                            )}
                          </>
                        ) : p.pickupRequired === false || p.isSelfDrop ? (
                          <Badge className='bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 border border-indigo-400/40 text-[10px] font-bold px-2 py-0.5'>
                            Self-Drop
                          </Badge>
                        ) : isInRoute ? (
                          <Badge className='bg-sky-500/10 text-sky-600 dark:text-sky-400 border border-sky-500/30 text-[10px] font-bold px-2 py-0.5 animate-pulse'>
                            <Truck className='h-3 w-3 mr-1' />
                            In Route
                          </Badge>
                        ) : (
                          <Badge className='bg-amber-500/10 text-amber-600 dark:text-amber-400 border border-amber-500/30 text-[10px] font-bold px-2 py-0.5'>
                            <Clock className='h-3 w-3 mr-1' />
                            Pending Pickup
                          </Badge>
                        )}
                      </div>
                    </div>
                  </CardHeader>

                  <CardContent className='p-3.5 pt-0 space-y-2.5 text-xs'>
                    {/* Multi-Location Stops or Primary Pickup Location */}
                    <div className='p-2.5 rounded-xl bg-muted/40 border border-border/60 space-y-2'>
                      {p.pickupLocations && p.pickupLocations.length > 0 ? (
                        <div className='space-y-2'>
                          <div className='flex items-center justify-between text-[11px] font-bold text-primary'>
                            <span>📍 Pickup Itinerary ({p.pickupLocations.length} Stop{p.pickupLocations.length > 1 ? 's' : ''})</span>
                            {p.pickupLocations.length > 1 && (
                              <Badge variant='outline' className='text-[9px] px-1.5 py-0 border-primary/30 text-primary bg-primary/5 font-bold'>
                                Multi-Stop Route
                              </Badge>
                            )}
                          </div>
                          {p.pickupLocations.map((loc: any, idx: number) => {
                            const stopAddress = (loc.location || addressToNavigate || '').trim()
                            const stopPhone = (loc.phoneNumber || phoneToCall || '').trim()
                            const isStopCollected = !!loc.isPickedUp
                            return (
                              <div
                                key={idx}
                                className={`p-2.5 rounded-xl border space-y-2 shadow-2xs transition-all ${
                                  isStopCollected
                                    ? 'bg-emerald-500/10 border-emerald-500/40 text-foreground'
                                    : 'bg-background border-border/80'
                                }`}
                              >
                                <div className='flex items-start justify-between gap-2'>
                                  <div className='flex items-start gap-1.5 min-w-0 flex-1'>
                                    <span
                                      className={`shrink-0 rounded text-[10px] font-black px-1.5 py-0.5 mt-0.5 ${
                                        isStopCollected
                                          ? 'bg-emerald-600 text-white'
                                          : 'bg-primary/15 text-primary'
                                      }`}
                                    >
                                      Stop #{idx + 1}
                                    </span>
                                    <div className='text-foreground font-semibold text-xs leading-snug break-words'>
                                      {stopAddress}
                                    </div>
                                  </div>

                                  <div className='flex items-center gap-1.5 shrink-0'>
                                    <Button
                                      size='sm'
                                      type='button'
                                      variant={isStopCollected ? 'default' : 'outline'}
                                      onClick={() => handleToggleStopStatus(p.id, loc.id, isStopCollected)}
                                      className={`h-6 px-2 text-[10px] font-bold ${
                                        isStopCollected
                                          ? 'bg-emerald-600 hover:bg-emerald-700 text-white'
                                          : 'text-emerald-700 dark:text-emerald-400 hover:bg-emerald-50 border-emerald-500/40'
                                      }`}
                                    >
                                      {isStopCollected ? '✓ Collected' : 'Mark Collected'}
                                    </Button>

                                    {stopAddress && (
                                      <Button
                                        size='sm'
                                        type='button'
                                        variant='secondary'
                                        onClick={() => handleOpenMaps(stopAddress)}
                                        className='h-6 px-2 text-[10px] font-bold bg-primary/10 text-primary hover:bg-primary/20 border border-primary/30'
                                      >
                                        <Navigation className='h-3 w-3 mr-1 text-primary' /> Maps
                                      </Button>
                                    )}
                                  </div>
                                </div>

                                {stopPhone && (
                                  <div className='flex items-center gap-2 pt-0.5'>
                                    <button
                                      type='button'
                                      onClick={() => setContactTarget({
                                        name: loc.locationName || `Stop #${idx + 1}`,
                                        phone: stopPhone,
                                        role: 'sender',
                                        trackingNumber: p.trackingNumber || p.enquiryNumber,
                                      })}
                                      className='inline-flex items-center gap-1.5 text-[11px] text-emerald-600 dark:text-emerald-400 font-bold hover:underline cursor-pointer'
                                    >
                                      <MessageCircle className='h-3 w-3 text-emerald-500' />
                                      <span>WhatsApp / Call: {stopPhone}</span>
                                    </button>
                                  </div>
                                )}

                                {loc.note && (
                                  <div className='text-[10px] font-medium bg-amber-500/10 text-amber-800 dark:text-amber-300 px-2 py-1 rounded-md border border-amber-500/20'>
                                    <strong className='text-amber-900 dark:text-amber-200'>Stop Note:</strong> {loc.note}
                                  </div>
                                )}
                              </div>
                            )
                          })}
                        </div>
                      ) : (
                        <div className='flex items-start justify-between gap-2'>
                          <div className='flex items-start gap-2 min-w-0'>
                            <MapPin className='h-4 w-4 text-rose-500 shrink-0 mt-0.5' />
                            <div className='min-w-0'>
                              <div className='text-foreground font-semibold leading-snug break-words'>
                                {addressToNavigate}
                              </div>
                              {p.preferredTime && (
                                <div className='text-[10px] text-amber-600 dark:text-amber-400 font-medium mt-0.5'>
                                  ⏱ {p.preferredTime}
                                </div>
                              )}
                            </div>
                          </div>

                          <Button
                            size='sm'
                            type='button'
                            variant='secondary'
                            onClick={() => handleOpenMaps(addressToNavigate)}
                            className='h-7 px-2.5 bg-primary/10 text-primary hover:bg-primary/20 border border-primary/30 text-[11px] font-bold shrink-0'
                          >
                            <Navigation className='h-3 w-3 mr-1 text-primary' />
                            Maps
                          </Button>
                        </div>
                      )}
                    </div>

                    {/* Cargo Specs Summary */}
                    <div className='grid grid-cols-2 gap-2 text-[11px]'>
                      <div className='p-2 rounded-lg bg-muted/40 border border-border/60 flex items-center justify-between'>
                        <span className='text-muted-foreground'>Commodity:</span>
                        <span className='font-bold text-foreground truncate max-w-[110px]' title={p.commodity}>
                          {p.commodity || 'General Cargo'}
                        </span>
                      </div>

                      <div className='p-2 rounded-lg bg-muted/40 border border-border/60 flex items-center justify-between'>
                        <span className='text-muted-foreground'>Est. Weight:</span>
                        <span className='font-bold text-amber-600 dark:text-amber-400'>
                          ~{p.weight || 1} kg ({p.noOfBox || 1} box)
                        </span>
                      </div>
                    </div>

                    {/* Destination & Picked Time */}
                    <div className='flex items-center justify-between text-[11px] text-muted-foreground px-1'>
                      <div>
                        Destination: <strong className='text-foreground'>{p.receiverCountry || 'Global'}</strong>
                        {p.receiverCity ? ` (${p.receiverCity})` : ''}
                      </div>
                      {p.pickedUpAt && (
                        <div className='text-emerald-600 dark:text-emerald-400 font-mono text-[10px] font-bold'>
                          Picked: {new Date(p.pickedUpAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                        </div>
                      )}
                    </div>

                    {p.pickupNotes && (
                      <div className='p-2 rounded-lg bg-amber-500/10 border border-amber-500/30 text-[11px] text-amber-800 dark:text-amber-300'>
                        <span className='font-bold'>Dispatch Note:</span> {p.pickupNotes}
                      </div>
                    )}

                    {/* Expand / Collapse Details Toggle Button */}
                    <button
                      type='button'
                      onClick={() => toggleExpandPickup(p.id)}
                      className='w-full py-1.5 px-2 rounded-lg border border-border/80 bg-background hover:bg-muted/50 text-[11px] font-bold text-primary flex items-center justify-center gap-1.5 transition-colors cursor-pointer'
                    >
                      {expandedPickupIds.includes(p.id) ? (
                        <>
                          <ChevronUp className='h-3.5 w-3.5' />
                          <span>Collapse Consignment Details</span>
                        </>
                      ) : (
                        <>
                          <ChevronDown className='h-3.5 w-3.5' />
                          <span>Expand All Consignment Details {p.pickupLocations && p.pickupLocations.length > 1 ? `(${p.pickupLocations.length} Stops)` : ''}</span>
                        </>
                      )}
                    </button>

                    {/* Expanded Consignment Details Panel */}
                    {expandedPickupIds.includes(p.id) && (
                      <div className='p-3 rounded-xl bg-muted/30 border border-border/80 space-y-3 text-[11px] animate-in fade-in-50 duration-150'>
                        {/* Sender Complete Details */}
                        <div className='space-y-1 border-b border-border/60 pb-2.5'>
                          <div className='font-bold text-foreground text-xs flex items-center gap-1'>
                            <span>👤 Sender / Pickup Contact</span>
                          </div>
                          <div className='text-muted-foreground'>
                            <strong className='text-foreground'>{p.senderName || 'Sender'}</strong>
                            {p.senderPhone && (
                              <span className='inline-flex items-center gap-1 ml-1'>
                                ·{' '}
                                <button
                                  type='button'
                                  onClick={() => setContactTarget({
                                    name: p.senderName || 'Sender',
                                    phone: p.senderPhone,
                                    role: 'sender',
                                    trackingNumber: p.trackingNumber || p.enquiryNumber,
                                  })}
                                  className='text-primary hover:underline font-semibold cursor-pointer inline-flex items-center gap-1'
                                >
                                  <Phone className='h-3 w-3 inline text-emerald-500' />
                                  {p.senderPhone}
                                </button>
                              </span>
                            )}
                            {p.senderEmail && <div>Email: {p.senderEmail}</div>}
                            <div className='mt-0.5 text-foreground leading-snug'>
                              {combinedSenderAddress || p.senderAddress || 'Kathmandu, Nepal'}
                            </div>
                          </div>
                        </div>

                        {/* Consignee Complete Details */}
                        <div className='space-y-1 border-b border-border/60 pb-2.5'>
                          <div className='font-bold text-foreground text-xs flex items-center gap-1'>
                            <span>📦 Consignee / Delivery Destination</span>
                          </div>
                          <div className='text-muted-foreground'>
                            <strong className='text-foreground'>{p.receiverName || 'Consignee'}</strong>
                            {p.receiverPhone && (
                              <span className='inline-flex items-center gap-1 ml-1'>
                                ·{' '}
                                <button
                                  type='button'
                                  onClick={() => setContactTarget({
                                    name: p.receiverName || 'Consignee',
                                    phone: p.receiverPhone,
                                    role: 'consignee',
                                    destinationCountry: p.receiverCountry,
                                    trackingNumber: p.trackingNumber || p.enquiryNumber,
                                  })}
                                  className='text-emerald-600 dark:text-emerald-400 hover:underline font-semibold cursor-pointer inline-flex items-center gap-1'
                                >
                                  <MessageCircle className='h-3 w-3 inline text-emerald-500' />
                                  WhatsApp / Call {p.receiverCountry ? `(${p.receiverCountry})` : ''}
                                </button>
                              </span>
                            )}
                            <div>Country: <strong className='text-foreground'>{p.receiverCountry || 'Global'}</strong> {p.receiverCity ? `(${p.receiverCity})` : ''}</div>
                            {p.receiverAddress && <div className='leading-snug text-foreground'>{p.receiverAddress}</div>}
                          </div>
                        </div>

                        {/* Box Breakdown & Specs */}
                        {p.boxes && p.boxes.length > 0 && (
                          <div className='space-y-1 border-b border-border/60 pb-2.5'>
                            <div className='font-bold text-foreground text-xs flex items-center gap-1'>
                              <span>📦 Box Breakdown ({p.boxes.length} Box{p.boxes.length > 1 ? 'es' : ''})</span>
                            </div>
                            <div className='space-y-1'>
                              {p.boxes.map((b: any, bIdx: number) => (
                                <div key={bIdx} className='p-1.5 rounded-md bg-background border border-border/60 flex items-center justify-between'>
                                  <span className='font-medium text-foreground'>Box #{bIdx + 1} {b.dimensions ? `(${b.dimensions} cm)` : ''}</span>
                                  <span className='font-bold text-amber-600 dark:text-amber-400'>{b.weight ? `${Number(Number(b.weight).toFixed(2))} kg` : 'Wt pending'}</span>
                                </div>
                              ))}
                            </div>
                          </div>
                        )}

                        {/* Quick Action: Mark Picked Up directly from expanded details */}
                        {!isDone && (
                          <div className='pt-1 flex gap-2'>
                            <Button
                              size='sm'
                              className='flex-1 h-8 bg-emerald-600 hover:bg-emerald-500 text-white font-bold text-xs'
                              onClick={() => handleOpenWeighModal(p)}
                            >
                              <Scale className='h-3.5 w-3.5 mr-1.5' />
                              Pickup & Weigh
                            </Button>
                          </div>
                        )}
                      </div>
                    )}

                    {/* Verified proof thumbnail if picked up */}
                    {(p.weightProofImages?.length > 0 || p.weightProofImageUrl) && (() => {
                      const proofList: string[] = Array.isArray(p.weightProofImages) && p.weightProofImages.length > 0
                        ? p.weightProofImages
                        : (p.weightProofImageUrl ? String(p.weightProofImageUrl).split(',').map((u: string) => u.trim()).filter(Boolean) : [])
                      if (proofList.length === 0) return null
                      const firstUrl = proofList[0].startsWith('http') ? proofList[0] : `${API_BASE}${proofList[0].startsWith('/') ? '' : '/'}${proofList[0]}`
                      return (
                        <div className='flex items-center gap-2 p-1.5 rounded-lg bg-emerald-500/10 border border-emerald-500/30'>
                          <img
                            src={firstUrl}
                            alt='Scale Proof'
                            className='h-10 w-10 object-cover rounded-md border border-emerald-500/40 bg-black/5'
                          />
                          <div className='text-[10px] text-emerald-700 dark:text-emerald-300'>
                            <div className='font-bold flex items-center gap-1.5'>
                              <span>Verified Scale Proof</span>
                              {proofList.length > 1 && (
                                <Badge variant='outline' className='text-[9px] px-1 py-0 h-4 border-emerald-500/40'>
                                  {proofList.length} photos
                                </Badge>
                              )}
                            </div>
                            <div>Actual Scale Weight: {p.weight} kg</div>
                          </div>
                        </div>
                      )
                    })()}
                  </CardContent>

                  {/* Card Actions Footer */}
                  <CardFooter className='p-3.5 pt-0 flex flex-col gap-2'>
                    {/* Row 1: Contact Customer / WhatsApp Buttons */}
                    {(phoneToCall || (p.receiverPhone && p.receiverPhone !== phoneToCall)) && (
                      <div className='flex items-center gap-2 w-full'>
                        {phoneToCall && (
                          <Button
                            type='button'
                            variant='outline'
                            onClick={() => setContactTarget({
                              name: p.senderName || 'Sender',
                              phone: phoneToCall,
                              role: 'sender',
                              trackingNumber: p.trackingNumber || p.enquiryNumber,
                            })}
                            className='flex-1 text-xs h-9 border-border bg-muted/40 hover:bg-muted text-foreground font-bold cursor-pointer'
                          >
                            <MessageCircle className='h-3.5 w-3.5 mr-1.5 text-emerald-600 dark:text-emerald-400' />
                            Call / WhatsApp
                          </Button>
                        )}
                        {p.receiverPhone && p.receiverPhone !== phoneToCall && (
                          <Button
                            type='button'
                            variant='outline'
                            onClick={() => setContactTarget({
                              name: p.receiverName || 'Consignee',
                              phone: p.receiverPhone,
                              role: 'consignee',
                              destinationCountry: p.receiverCountry,
                              trackingNumber: p.trackingNumber || p.enquiryNumber,
                            })}
                            className='h-9 px-3 text-xs border-emerald-500/30 bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 font-bold cursor-pointer'
                            title={`WhatsApp Consignee ${p.receiverCountry ? `(${p.receiverCountry})` : ''}`}
                          >
                            <MessageCircle className='h-3.5 w-3.5 mr-1 text-emerald-500' />
                            WhatsApp
                          </Button>
                        )}
                      </div>
                    )}

                    {/* Row 2: Status Action Button (Full Width Touch Target) */}
                    <div className='w-full'>
                      {!isDone ? (
                        p.pickupRequired === false || p.isSelfDrop ? (
                          <Button
                            className='w-full text-xs h-10 bg-indigo-600 hover:bg-indigo-500 text-white font-black shadow-xs flex items-center justify-center'
                            onClick={() => handleOpenWeighModal(p)}
                          >
                            <Scale className='h-3.5 w-3.5 mr-1.5' />
                            Verify Wt & Dimensions
                          </Button>
                        ) : isInRoute ? (
                          <Button
                            className='w-full text-xs h-10 bg-emerald-600 hover:bg-emerald-500 text-white font-black shadow-xs flex items-center justify-center'
                            onClick={() => handleOpenWeighModal(p)}
                          >
                            <Scale className='h-3.5 w-3.5 mr-1.5' />
                            Pickup & Weigh
                          </Button>
                        ) : (
                          <Button
                            className='w-full text-xs h-10 bg-sky-600 hover:bg-sky-500 text-white font-black shadow-xs flex items-center justify-center'
                            onClick={() => handleStartRoute(p)}
                          >
                            <Truck className='h-3.5 w-3.5 mr-1.5' />
                            Start Route
                          </Button>
                        )
                      ) : (p.shipmentId || ['SHIPMENT_CREATED', 'IN_TRANSIT', 'ARRIVED_AT_HUB', 'CARRIER_SCANNED', 'DELIVERED'].includes((p.status || '').toUpperCase())) ? (
                        <Button
                          variant='outline'
                          disabled
                          className='w-full text-xs h-9 border-border bg-muted/20 text-muted-foreground/50 cursor-not-allowed opacity-50 flex items-center justify-center'
                          title='Box details and notes are locked once shipment is created'
                        >
                          <Lock className='h-3.5 w-3.5 mr-1 text-muted-foreground/50' />
                          Re-inspect / Edit
                        </Button>
                      ) : (
                        <Button
                          variant='outline'
                          className='w-full text-xs h-9 border-border bg-muted/30 text-muted-foreground hover:text-foreground flex items-center justify-center'
                          onClick={() => handleOpenWeighModal(p)}
                        >
                          <Scale className='h-3.5 w-3.5 mr-1 text-muted-foreground' />
                          Re-inspect / Edit
                        </Button>
                      )}
                    </div>
                  </CardFooter>
                </Card>
              )
            })}
            </div>
          </div>
        )}
      </main>

      {/* ─── Mobile Bottom Navigation Bar ──────────────────────────────────── */}
      <nav className='fixed bottom-0 left-0 right-0 z-40 bg-card/95 backdrop-blur-lg border-t border-border px-3 py-1.5'>
        <div className='max-w-md landscape:max-w-4xl mx-auto grid grid-cols-4 gap-1 text-center'>
          <button
            onClick={() => setActiveTab('pending')}
            className={`py-1.5 flex flex-col items-center justify-center rounded-xl transition-all ${
              activeTab === 'pending'
                ? 'text-amber-600 dark:text-amber-400 bg-amber-500/10'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            <div className='relative'>
              <Clock className='h-5 w-5' />
              {pendingCount > 0 && (
                <span className='absolute -top-1 -right-2 px-1 rounded-full text-[9px] font-black bg-amber-500 text-slate-950'>
                  {pendingCount}
                </span>
              )}
            </div>
            <span className='text-[10px] font-bold mt-1'>Pending</span>
          </button>

          <button
            onClick={() => setActiveTab('assigned')}
            className={`py-1.5 flex flex-col items-center justify-center rounded-xl transition-all ${
              activeTab === 'assigned'
                ? 'text-sky-600 dark:text-sky-400 bg-sky-500/10'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            <div className='relative'>
              <Truck className='h-5 w-5' />
              {assignedCount > 0 && (
                <span className='absolute -top-1 -right-2 px-1 rounded-full text-[9px] font-black bg-sky-600 text-white'>
                  {assignedCount}
                </span>
              )}
            </div>
            <span className='text-[10px] font-bold mt-1'>In Route</span>
          </button>

          <button
            onClick={() => setActiveTab('picked_up')}
            className={`py-1.5 flex flex-col items-center justify-center rounded-xl transition-all ${
              activeTab === 'picked_up'
                ? 'text-emerald-600 dark:text-emerald-400 bg-emerald-500/10'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            <CheckCircle2 className='h-5 w-5' />
            <span className='text-[10px] font-bold mt-1'>Collected</span>
          </button>

          <button
            onClick={() => {
              toggleOnline(!isOnline)
            }}
            className={`py-1.5 flex flex-col items-center justify-center rounded-xl transition-all ${
              isOnline ? 'text-emerald-600 dark:text-emerald-400' : 'text-muted-foreground'
            }`}
          >
            <Radio className={`h-5 w-5 ${isOnline ? 'animate-pulse' : ''}`} />
            <span className='text-[10px] font-bold mt-1'>{isOnline ? 'Active' : 'Paused'}</span>
          </button>
        </div>
      </nav>

      {/* ─── App & Alerts Settings ──────────────────────────────────────────── */}
      <Dialog open={setupOpen} onOpenChange={setSetupOpen}>
        <DialogContent className='bg-card border-border text-card-foreground max-w-sm w-[92vw] rounded-2xl p-4'>
          <DialogHeader className='text-left'>
            <DialogTitle className='text-base font-black flex items-center gap-2'>
              <Bell className='h-4 w-4 text-primary' />
              App & Alerts
            </DialogTitle>
            <DialogDescription className='text-xs'>
              Install the app and get new pickups as notifications.
            </DialogDescription>
          </DialogHeader>
          <RiderAppSetup pwa={pwa} alertsActive={isOnline} variant='panel' />
        </DialogContent>
      </Dialog>

      {/* ─── Mobile-First Weighing & Proof Inspection Modal ─────────────────── */}
      <Dialog open={isWeighModalOpen} onOpenChange={(open) => { if (!submittingWeigh) setIsWeighModalOpen(open) }}>
        <DialogContent
          className='bg-card border-border text-card-foreground max-w-lg w-[95vw] rounded-2xl max-h-[92dvh] overflow-y-auto overscroll-contain p-4 pb-0 sm:p-6 sm:pb-0'
          onInteractOutside={(e) => {
            if (submittingWeigh) e.preventDefault()
          }}
        >
          <DialogHeader className='text-left pb-2'>
            <DialogTitle className='text-lg font-black text-foreground flex items-center gap-2'>
              <Scale className='h-5 w-5 text-emerald-600 dark:text-emerald-400' />
              Verify Weight & Dimensions
            </DialogTitle>
            <DialogDescription className='text-xs text-muted-foreground'>
              Record verified scale weight and capture photo proof for {selectedPickup?.trackingNumber}.
            </DialogDescription>
          </DialogHeader>

          <div className='space-y-4 py-2 text-xs'>
            {/* Sender Summary Card */}
            <div className='p-2.5 rounded-xl bg-muted/40 border border-border flex items-center justify-between'>
              <div>
                <div className='font-bold text-foreground'>{selectedPickup?.senderName}</div>
                {selectedPickup?.receiverName && (
                  <div className='text-[11px] text-muted-foreground'>
                    To: <strong className='text-foreground'>{selectedPickup.receiverName}</strong>
                    {selectedPickup.receiverCountry ? ` (${selectedPickup.receiverCountry})` : ''}
                  </div>
                )}
                <div className='text-[11px] text-muted-foreground'>{selectedPickup?.commodity || 'Cargo'}</div>
              </div>
              <Badge variant='outline' className='font-mono text-primary border-border'>
                {selectedPickup?.trackingNumber}
              </Badge>
            </div>

            {/* 1. Camera Photo Capture & Gallery Picker */}
            <div className='space-y-2'>
              <label className='font-bold text-foreground flex items-center justify-between'>
                <span>Scale Proof & Box Photos</span>
                <span className='text-[11px] text-emerald-600 dark:text-emerald-400 font-normal'>
                  {photoProcessing
                    ? `Preparing ${photoProcessing.done}/${photoProcessing.total}...`
                    : existingImages.length + newPhotos.length > 0
                    ? `${existingImages.length + newPhotos.length} photo${existingImages.length + newPhotos.length > 1 ? 's' : ''}`
                    : 'Camera or Gallery'}
                </span>
              </label>

              <div className='grid grid-cols-2 gap-2'>
                {/* Direct Camera Snap Button */}
                <label
                  onClick={() => (window as any).NetPackNative?.setPreferCamera?.(true)}
                  className={`flex items-center justify-center gap-2 h-12 rounded-xl border-2 border-dashed border-emerald-500/50 bg-emerald-500/5 hover:bg-emerald-500/15 text-emerald-700 dark:text-emerald-400 cursor-pointer transition-all ${photoProcessing || submittingWeigh ? 'opacity-50 pointer-events-none' : ''}`}
                >
                  <Camera className='h-5 w-5' />
                  <span className='text-xs font-bold'>Camera</span>
                  <input
                    type='file'
                    accept='image/*'
                    capture='environment'
                    onChange={handlePhotoCapture}
                    className='hidden'
                  />
                </label>

                {/* Gallery / Multi-Image Upload Button */}
                <label
                  onClick={() => (window as any).NetPackNative?.setPreferCamera?.(false)}
                  className={`flex items-center justify-center gap-2 h-12 rounded-xl border-2 border-dashed border-primary/50 bg-primary/5 hover:bg-primary/15 text-primary cursor-pointer transition-all ${photoProcessing || submittingWeigh ? 'opacity-50 pointer-events-none' : ''}`}
                >
                  <ImageIcon className='h-5 w-5' />
                  <span className='text-xs font-bold'>Gallery</span>
                  <input
                    type='file'
                    accept='image/*'
                    multiple
                    onChange={handlePhotoCapture}
                    className='hidden'
                  />
                </label>
              </div>

              {photoProcessing && (
                <div className='h-1.5 w-full rounded-full bg-muted overflow-hidden'>
                  <div
                    className='h-full bg-emerald-500 transition-all'
                    style={{ width: `${Math.round((photoProcessing.done / photoProcessing.total) * 100)}%` }}
                  />
                </div>
              )}

              {(existingImages.length > 0 || newPhotos.length > 0) && (
                <div className='grid grid-cols-4 gap-2'>
                  {/* Existing Saved Photos */}
                  {existingImages.map((url, idx) => {
                    const fullUrl = url.startsWith('http') ? url : `${API_BASE}${url.startsWith('/') ? '' : '/'}${url}`
                    return (
                      <div key={`existing-${url}-${idx}`} className='relative aspect-square rounded-xl overflow-hidden border border-emerald-500/50 bg-black/10'>
                        <img src={fullUrl} alt='Saved Proof' loading='lazy' decoding='async' className='h-full w-full object-cover' />
                        <span className='absolute bottom-1 left-1 bg-black/70 text-white text-[9px] font-mono px-1 rounded'>
                          Saved
                        </span>
                        <button
                          type='button'
                          disabled={submittingWeigh}
                          onClick={() => setExistingImages((prev) => prev.filter((_, i) => i !== idx))}
                          className='absolute top-0.5 right-0.5 h-7 w-7 flex items-center justify-center bg-rose-600 text-white rounded-full hover:bg-rose-700 shadow'
                          title='Delete photo'
                          aria-label='Delete photo'
                        >
                          <X className='h-3.5 w-3.5' />
                        </button>
                      </div>
                    )
                  })}

                  {/* Newly Picked/Snapped Photos */}
                  {newPhotos.map((photo, idx) => (
                    <div key={photo.key} className='relative aspect-square rounded-xl overflow-hidden border border-primary bg-black/10'>
                      <img src={photo.previewUrl} alt='New Proof' decoding='async' className='h-full w-full object-cover' />
                      <span className='absolute bottom-1 left-1 bg-primary/90 text-white text-[9px] font-mono px-1 rounded'>
                        {photo.uploadedUrl ? 'Sent' : `New #${idx + 1}`}
                      </span>
                      <button
                        type='button'
                        disabled={submittingWeigh}
                        onClick={() => handleRemovePhoto(photo.key)}
                        className='absolute top-0.5 right-0.5 h-7 w-7 flex items-center justify-center bg-rose-600 text-white rounded-full hover:bg-rose-700 shadow'
                        title='Remove photo'
                        aria-label='Remove photo'
                      >
                        <X className='h-3.5 w-3.5' />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* 2. Scale Weight Input with Quick Increments */}
            <div className='space-y-1.5'>
              <label className='font-bold text-foreground flex items-center justify-between'>
                <span>Actual Scale Weight (kg)</span>
                <span className='text-amber-600 dark:text-amber-400 font-mono'>Required</span>
              </label>
              <div className='flex items-center gap-2'>
                <Input
                  type='number'
                  inputMode='decimal'
                  step='0.1'
                  value={actualWeight}
                  onChange={(e) => setActualWeight(e.target.value)}
                  placeholder='e.g. 14.5'
                  className='bg-background border-input text-base font-black text-foreground h-11 focus-visible:ring-emerald-500'
                />
                {/* Preset quick buttons */}
                <div className='flex items-center gap-1 shrink-0'>
                  {[5, 10, 20].map((inc) => (
                    <Button
                      key={inc}
                      type='button'
                      size='sm'
                      variant='outline'
                      className='h-11 px-2.5 text-xs font-bold border-border bg-card text-foreground hover:bg-muted'
                      onClick={() => {
                        const cur = parseFloat(actualWeight) || 0
                        setActualWeight(String((cur + inc).toFixed(1)))
                      }}
                    >
                      +{inc}kg
                    </Button>
                  ))}
                </div>
              </div>
            </div>

            {/* 3. Box Dimensions & Volumetric Calc */}
            <div className='space-y-2'>
              <div className='flex items-center justify-between'>
                <span className='font-bold text-foreground flex items-center gap-1'>
                  <BoxIcon className='h-3.5 w-3.5 text-primary' />
                  Boxes & Dimensions ({boxes.length})
                </span>
                {boxes.length > 2 && (
                  <Button
                    type='button'
                    size='sm'
                    variant='ghost'
                    className='h-8 text-primary text-xs px-2'
                    onClick={() =>
                      setBoxes((prev) =>
                        [...prev].sort(
                          (a, b) => (parseInt(String(a.boxNo), 10) || 9999) - (parseInt(String(b.boxNo), 10) || 9999)
                        )
                      )
                    }
                  >
                    Sort by Box No
                  </Button>
                )}
              </div>

              <div className='space-y-2'>
                {boxes.map((b, idx) => (
                  <div
                    key={b.uid || `box-${b.id ?? idx}`}
                    className='p-2.5 rounded-xl bg-muted/40 border border-border space-y-1.5'
                  >
                    <div className='flex items-center justify-between'>
                      {(() => {
                        const n = parseInt(String(b.boxNo ?? ''), 10)
                        const dup = n > 0 && boxes.some((o, j) => j !== idx && parseInt(String(o.boxNo ?? ''), 10) === n)
                        const bad = !(n > 0) || n > boxes.length || dup
                        return (
                          <label className='flex items-center gap-2'>
                            <span className='font-bold text-foreground text-xs'>Box No</span>
                            <Input
                              type='number'
                              inputMode='numeric'
                              min={1}
                              value={b.boxNo ?? ''}
                              onChange={(e) => handleUpdateBox(idx, 'boxNo', e.target.value.replace(/[^0-9]/g, ''))}
                              onFocus={(e) => e.currentTarget.select()}
                              aria-invalid={bad}
                              className={`h-9 w-16 bg-background text-base font-black text-center px-1 ${bad ? 'border-rose-500 text-rose-600 focus-visible:ring-rose-500' : 'border-input text-foreground'}`}
                            />
                            {dup && <span className='text-[10px] font-bold text-rose-600'>Repeated</span>}
                            {!dup && n > boxes.length && <span className='text-[10px] font-bold text-rose-600'>Max {boxes.length}</span>}
                          </label>
                        )
                      })()}
                      {boxes.length > 1 && (
                        <Button
                          type='button'
                          size='sm'
                          variant='ghost'
                          className='h-8 px-2 text-rose-500 hover:text-rose-600 text-xs'
                          onClick={() => handleRemoveBox(idx)}
                        >
                          <Trash2 className='h-3.5 w-3.5 mr-1' />
                          Remove
                        </Button>
                      )}
                    </div>
                    <div className='grid grid-cols-4 gap-1.5'>
                      {([
                        ['length', 'L (cm)'],
                        ['breadth', 'W (cm)'],
                        ['height', 'H (cm)'],
                      ] as const).map(([field, label]) => (
                        <label key={field} className='block'>
                          <span className='text-[10px] text-muted-foreground uppercase'>{label}</span>
                          <Input
                            type='number'
                            inputMode='decimal'
                            value={b[field]}
                            onChange={(e) => handleUpdateBox(idx, field, e.target.value)}
                            onFocus={(e) => e.currentTarget.select()}
                            className='h-10 bg-background border-input text-base text-foreground px-1.5'
                          />
                        </label>
                      ))}
                      <label className='block'>
                        <span className='text-[10px] text-emerald-600 dark:text-emerald-400 font-bold uppercase'>Wt (kg)</span>
                        <Input
                          type='number'
                          inputMode='decimal'
                          step='0.1'
                          placeholder='kg'
                          value={b.weight}
                          onChange={(e) => handleUpdateBox(idx, 'weight', e.target.value)}
                          className='h-10 bg-background border-input text-base text-foreground font-semibold px-1.5 focus-visible:ring-emerald-500'
                        />
                      </label>
                    </div>
                  </div>
                ))}
                <div ref={boxListEndRef} />
              </div>

              <Button
                type='button'
                variant='outline'
                className='w-full h-10 border-dashed border-primary/50 text-primary text-xs font-bold'
                onClick={handleAddBox}
              >
                <Plus className='h-4 w-4 mr-1' />
                Add Box {boxes.length > 0 ? '(same size as last)' : ''}
              </Button>

              {/* Volumetric Summary */}
              <div className='flex items-center justify-between p-2 rounded-lg bg-primary/10 border border-primary/30 text-[11px] text-primary'>
                <span>Volumetric Weight ((L×W×H)/5000):</span>
                <span className='font-bold text-foreground'>{computedVolumetricWeight.toFixed(2)} kg</span>
              </div>
            </div>

            {/* 4. Notes */}
            <div className='space-y-1'>
              <label className='font-bold text-foreground'>Rider Notes / Warehouse Memo</label>
              <Input
                value={riderNotes}
                onChange={(e) => setRiderNotes(e.target.value)}
                placeholder='e.g. 2 boxes securely packed and sealed, received from sender'
                className='bg-background border-input text-base h-10 text-foreground'
              />
            </div>
          </div>

          <DialogFooter className='sticky bottom-0 z-10 -mx-4 sm:-mx-6 px-4 sm:px-6 py-3 bg-card/95 backdrop-blur border-t border-border flex-row gap-2'>
            <Button
              type='button'
              variant='outline'
              disabled={submittingWeigh}
              className='border-border bg-card text-foreground text-xs h-11'
              onClick={() => setIsWeighModalOpen(false)}
            >
              Cancel
            </Button>
            <Button
              type='button'
              disabled={submittingWeigh || !!photoProcessing}
              className='bg-emerald-600 hover:bg-emerald-500 text-white font-black text-xs h-11 flex-1 shadow-xs'
              onClick={handleSubmitWeigh}
            >
              {submittingWeigh ? (
                <>
                  <RefreshCw className='h-4 w-4 mr-2 animate-spin' />
                  {submitStage || 'Saving Verification...'}
                </>
              ) : photoProcessing ? (
                <>
                  <RefreshCw className='h-4 w-4 mr-2 animate-spin' />
                  Preparing photos...
                </>
              ) : (
                <>
                  <CheckCircle2 className='h-4 w-4 mr-1.5' />
                  Complete Pickup & Weigh
                </>
              )}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* WhatsApp & Contact Options Modal */}
      <ContactOptionsModal target={contactTarget} onClose={() => setContactTarget(null)} />

      </div>
    </div>
  )
}
