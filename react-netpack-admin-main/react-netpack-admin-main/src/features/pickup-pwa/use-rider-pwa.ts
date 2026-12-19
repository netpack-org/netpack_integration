/**
 * Installable-app + Web Push support for the rider PWA (/pickup-pwa).
 *
 * Replaces what the Android APK did natively:
 * - app icon / full-screen launch  -> web app manifest + install prompt
 * - background alerts every 15 s  -> Web Push from the server (public/rider-sw.js)
 * - "Update Now" APK download      -> service worker update + reload
 */
import { useCallback, useEffect, useRef, useState } from 'react'

const SW_URL = '/rider-sw.js'
const SW_SCOPE = '/pickup-pwa'

export type PushStatus =
  | 'checking'
  | 'unsupported' // browser has no Web Push
  | 'needs-install' // iPhone/iPad: push only works from the Home Screen app
  | 'server-disabled' // backend has no VAPID keys
  | 'denied' // rider blocked notifications
  | 'off'
  | 'on'

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>
}

declare global {
  interface Window {
    __npInstallPrompt?: BeforeInstallPromptEvent | null
  }
}

export function isStandalone(): boolean {
  if (typeof window === 'undefined') return false
  return (
    window.matchMedia?.('(display-mode: standalone)').matches ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true
  )
}

export function isIOS(): boolean {
  if (typeof navigator === 'undefined') return false
  return (
    /iphone|ipad|ipod/i.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
  )
}

function pushSupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    'serviceWorker' in navigator &&
    'PushManager' in window &&
    'Notification' in window
  )
}

function urlBase64ToUint8Array(base64: string): Uint8Array<ArrayBuffer> {
  const padding = '='.repeat((4 - (base64.length % 4)) % 4)
  const raw = atob((base64 + padding).replace(/-/g, '+').replace(/_/g, '/'))
  const out = new Uint8Array(raw.length)
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i)
  return out
}

function sameKey(a: ArrayBuffer | null | undefined, b: Uint8Array): boolean {
  if (!a) return false
  const x = new Uint8Array(a)
  return x.length === b.length && x.every((v, i) => v === b[i])
}

async function getRegistration(): Promise<ServiceWorkerRegistration | null> {
  if (!('serviceWorker' in navigator)) return null
  return (await navigator.serviceWorker.getRegistration(SW_SCOPE)) ?? null
}

interface Options {
  apiBase: string
  token: string | null
  /** Rider's "Active" switch: when paused, the server stops pushing to this device */
  alertsActive: boolean
  /** Called when a push arrives while the app is open (refresh the list) */
  onPushReceived?: () => void
}

export function useRiderPwa({ apiBase, token, alertsActive, onPushReceived }: Options) {
  const [registration, setRegistration] = useState<ServiceWorkerRegistration | null>(null)
  const [updateReady, setUpdateReady] = useState(false)
  const [installed, setInstalled] = useState<boolean>(() => isStandalone())
  const [canPromptInstall, setCanPromptInstall] = useState<boolean>(
    () => typeof window !== 'undefined' && !!window.__npInstallPrompt
  )
  const [pushStatus, setPushStatus] = useState<PushStatus>('checking')
  const [busy, setBusy] = useState(false)
  const onPushRef = useRef(onPushReceived)
  onPushRef.current = onPushReceived
  const reloadingRef = useRef(false)

  // ─── Service worker: register, watch for updates ──────────────────────────
  useEffect(() => {
    if (!('serviceWorker' in navigator)) return
    let cancelled = false

    const watch = (reg: ServiceWorkerRegistration) => {
      if (reg.waiting && navigator.serviceWorker.controller) setUpdateReady(true)
      reg.addEventListener('updatefound', () => {
        const sw = reg.installing
        sw?.addEventListener('statechange', () => {
          if (sw.state === 'installed' && navigator.serviceWorker.controller) setUpdateReady(true)
        })
      })
    }

    navigator.serviceWorker
      .register(SW_URL, { scope: SW_SCOPE })
      .then((reg) => {
        if (cancelled) return
        setRegistration(reg)
        watch(reg)
      })
      .catch((err) => {
        // e.g. plain http on a non-localhost address: no offline mode or push
        void err
        if (!cancelled) setPushStatus('unsupported')
      })

    const onControllerChange = () => {
      if (reloadingRef.current) window.location.reload()
    }
    const onMessage = (event: MessageEvent) => {
      if (event.data?.type === 'PUSH_RECEIVED' || event.data?.type === 'NOTIFICATION_CLICKED') {
        onPushRef.current?.()
      }
    }
    // Check for a new version whenever the rider comes back to the app
    const onVisible = () => {
      if (document.visibilityState === 'visible') getRegistration().then((r) => r?.update().catch(() => {}))
    }

    navigator.serviceWorker.addEventListener('controllerchange', onControllerChange)
    navigator.serviceWorker.addEventListener('message', onMessage)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      cancelled = true
      navigator.serviceWorker.removeEventListener('controllerchange', onControllerChange)
      navigator.serviceWorker.removeEventListener('message', onMessage)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [])

  const applyUpdate = useCallback(() => {
    const waiting = registration?.waiting
    if (!waiting) {
      window.location.reload()
      return
    }
    reloadingRef.current = true
    waiting.postMessage({ type: 'SKIP_WAITING' })
  }, [registration])

  // ─── Install prompt ───────────────────────────────────────────────────────
  useEffect(() => {
    const onInstallable = () => setCanPromptInstall(true)
    const onInstalled = () => {
      setInstalled(true)
      setCanPromptInstall(false)
      window.__npInstallPrompt = null
    }
    const mq = window.matchMedia?.('(display-mode: standalone)')
    const onModeChange = () => setInstalled(isStandalone())
    window.addEventListener('np-installable', onInstallable)
    window.addEventListener('appinstalled', onInstalled)
    mq?.addEventListener?.('change', onModeChange)
    return () => {
      window.removeEventListener('np-installable', onInstallable)
      window.removeEventListener('appinstalled', onInstalled)
      mq?.removeEventListener?.('change', onModeChange)
    }
  }, [])

  const promptInstall = useCallback(async (): Promise<boolean> => {
    const evt = window.__npInstallPrompt
    if (!evt) return false
    await evt.prompt()
    const choice = await evt.userChoice.catch(() => ({ outcome: 'dismissed' as const }))
    window.__npInstallPrompt = null
    setCanPromptInstall(false)
    return choice.outcome === 'accepted'
  }, [])

  // ─── Web Push ─────────────────────────────────────────────────────────────
  const fetchConfig = useCallback(async (): Promise<{ enabled: boolean; publicKey: string | null }> => {
    try {
      const res = await fetch(`${apiBase}/api/pickups/push/config`)
      if (res.ok) return await res.json()
    } catch {
      // offline: treat as disabled
    }
    return { enabled: false, publicKey: null }
  }, [apiBase])

  const postSubscription = useCallback(
    async (path: 'subscribe' | 'unsubscribe', sub: PushSubscription, authToken: string) => {
      const json = sub.toJSON()
      const body =
        path === 'subscribe'
          ? { endpoint: json.endpoint, keys: json.keys, userAgent: navigator.userAgent }
          : { endpoint: json.endpoint }
      const res = await fetch(`${apiBase}/api/pickups/push/${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${authToken}` },
        body: JSON.stringify(body),
      })
      if (!res.ok) {
        const data = await res.json().catch(() => ({}))
        throw new Error(data.detail || `Could not ${path} this device`)
      }
    },
    [apiBase]
  )

  /** Works out the current status and keeps the server in step with the Active switch. */
  const refreshPushStatus = useCallback(async () => {
    if (!pushSupported()) {
      setPushStatus(isIOS() && !isStandalone() ? 'needs-install' : 'unsupported')
      return
    }
    if (Notification.permission === 'denied') {
      setPushStatus('denied')
      return
    }
    const cfg = await fetchConfig()
    if (!cfg.enabled || !cfg.publicKey) {
      setPushStatus('server-disabled')
      return
    }
    const reg = await navigator.serviceWorker.ready
    const sub = await reg.pushManager.getSubscription()
    if (!sub || Notification.permission !== 'granted') {
      setPushStatus('off')
      return
    }
    if (!sameKey(sub.options.applicationServerKey, urlBase64ToUint8Array(cfg.publicKey))) {
      // Server keys changed: this subscription can no longer receive pushes
      await sub.unsubscribe().catch(() => {})
      setPushStatus('off')
      return
    }
    if (token) {
      try {
        await postSubscription(alertsActive ? 'subscribe' : 'unsubscribe', sub, token)
      } catch {
        // offline: the next app open retries
      }
    }
    setPushStatus('on')
  }, [alertsActive, fetchConfig, postSubscription, token])

  useEffect(() => {
    if (!registration && pushSupported()) return // wait for the worker
    refreshPushStatus()
  }, [registration, refreshPushStatus])

  /** Must be called from a tap (iOS requires a user gesture for the permission prompt). */
  const enablePush = useCallback(async (): Promise<PushStatus> => {
    if (!token) throw new Error('Sign in first')
    if (!pushSupported()) {
      const status: PushStatus = isIOS() && !isStandalone() ? 'needs-install' : 'unsupported'
      setPushStatus(status)
      return status
    }
    setBusy(true)
    try {
      const permission = await Notification.requestPermission()
      if (permission !== 'granted') {
        const status: PushStatus = permission === 'denied' ? 'denied' : 'off'
        setPushStatus(status)
        return status
      }
      const cfg = await fetchConfig()
      if (!cfg.enabled || !cfg.publicKey) {
        setPushStatus('server-disabled')
        return 'server-disabled'
      }
      const key = urlBase64ToUint8Array(cfg.publicKey)
      const reg = await navigator.serviceWorker.ready
      let sub = await reg.pushManager.getSubscription()
      if (sub && !sameKey(sub.options.applicationServerKey, key)) {
        await sub.unsubscribe().catch(() => {})
        sub = null
      }
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key })
      await postSubscription(alertsActive ? 'subscribe' : 'unsubscribe', sub, token)
      setPushStatus('on')
      return 'on'
    } finally {
      setBusy(false)
    }
  }, [alertsActive, fetchConfig, postSubscription, token])

  /** Stops server pushes to this device. Call before clearing the token on sign-out. */
  const unregisterDevice = useCallback(
    async (authToken: string | null) => {
      if (!authToken || !pushSupported()) return
      try {
        const reg = await getRegistration()
        const sub = await reg?.pushManager.getSubscription()
        if (sub) await postSubscription('unsubscribe', sub, authToken)
      } catch {
        // best effort: a stale subscription is removed on its first failed push
      }
    },
    [postSubscription]
  )

  const sendTestPush = useCallback(async () => {
    if (!token) throw new Error('Sign in first')
    const res = await fetch(`${apiBase}/api/pickups/push/test`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(data.detail || 'Test alert failed')
    if (!data.sent) throw new Error('The push service did not accept the test alert. Turn alerts off and on again.')
    return data as { devices: number; sent: number }
  }, [apiBase, token])

  return {
    // install
    installed,
    canPromptInstall,
    isIOS: isIOS(),
    promptInstall,
    // update
    updateReady,
    applyUpdate,
    // push
    pushStatus,
    pushBusy: busy,
    enablePush,
    unregisterDevice,
    sendTestPush,
  }
}

export type RiderPwa = ReturnType<typeof useRiderPwa>

/** True when the rider still has a setup step to do (used to show the home-screen card). */
export function riderSetupIncomplete(pwa: RiderPwa): boolean {
  const installStepOpen = !pwa.installed && (pwa.canPromptInstall || pwa.isIOS)
  const pushStepOpen = pwa.pushStatus === 'off' || pwa.pushStatus === 'needs-install'
  return installStepOpen || pushStepOpen
}
