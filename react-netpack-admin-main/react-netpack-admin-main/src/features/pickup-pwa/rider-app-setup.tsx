import { useState } from 'react'
import { Bell, BellOff, BellRing, Download, PlusSquare, Share, Smartphone, X } from 'lucide-react'
import { toast } from 'sonner'
import type { RiderPwa } from './use-rider-pwa'

interface Props {
  pwa: RiderPwa
  alertsActive: boolean
  /** 'card' = home-screen reminder (dismissible), 'panel' = full settings in the dialog */
  variant: 'card' | 'panel'
  onDismiss?: () => void
}

export function RiderAppSetup({ pwa, alertsActive, variant, onDismiss }: Props) {
  const [testing, setTesting] = useState(false)
  const showInstall = !pwa.installed && (pwa.canPromptInstall || pwa.isIOS)

  const handleInstall = async () => {
    const accepted = await pwa.promptInstall()
    if (accepted) toast.success('NetPack Rider installed. Open it from your home screen.')
  }

  const handleEnablePush = async () => {
    try {
      const status = await pwa.enablePush()
      if (status === 'on') toast.success('Pickup alerts are on, even when the app is closed.')
      else if (status === 'denied') toast.error('Notifications are blocked. Allow them in your browser settings for this site.')
      else if (status === 'server-disabled') toast.error('Alerts are not set up on the server yet. Contact dispatch.')
      else if (status === 'needs-install') toast.info('On iPhone, add the app to your Home Screen first.')
    } catch (err) {
      toast.error((err as Error)?.message || 'Could not turn on alerts')
    }
  }

  const handleTest = async () => {
    setTesting(true)
    try {
      await pwa.sendTestPush()
      toast.success('Test alert sent. It should appear in a few seconds.')
    } catch (err) {
      toast.error((err as Error)?.message || 'Test alert failed')
    } finally {
      setTesting(false)
    }
  }

  const pushRow = (() => {
    switch (pwa.pushStatus) {
      case 'checking':
        return <Row icon={<Bell className='h-4 w-4' />} title='Pickup alerts' text='Checking this device…' />
      case 'on':
        return (
          <Row
            icon={<BellRing className='h-4 w-4 text-emerald-500' />}
            title={alertsActive ? 'Pickup alerts are on' : 'Pickup alerts are paused'}
            text={
              alertsActive
                ? 'New pickups arrive as notifications, even when the app is closed.'
                : 'Switch to Active in the bottom bar to receive alerts again.'
            }
            action={
              variant === 'panel' && alertsActive ? (
                <SmallButton onClick={handleTest} disabled={testing}>
                  {testing ? 'Sending…' : 'Send test'}
                </SmallButton>
              ) : null
            }
          />
        )
      case 'off':
        return (
          <Row
            icon={<Bell className='h-4 w-4 text-amber-500' />}
            title='Turn on pickup alerts'
            text='Get notified of new pickups even when the app is closed.'
            action={
              <SmallButton onClick={handleEnablePush} disabled={pwa.pushBusy} primary>
                {pwa.pushBusy ? 'Turning on…' : 'Turn on'}
              </SmallButton>
            }
          />
        )
      case 'needs-install':
        return (
          <Row
            icon={<BellOff className='h-4 w-4 text-amber-500' />}
            title='Alerts need the Home Screen app'
            text='On iPhone, notifications work after you add NetPack Rider to your Home Screen (iOS 16.4 or later).'
          />
        )
      case 'denied':
        return (
          <Row
            icon={<BellOff className='h-4 w-4 text-red-500' />}
            title='Notifications are blocked'
            text='Allow notifications for this site in your phone or browser settings, then reopen the app.'
          />
        )
      case 'server-disabled':
        return (
          <Row
            icon={<BellOff className='h-4 w-4 text-muted-foreground' />}
            title='Background alerts unavailable'
            text='The server is not set up for push alerts yet. Alerts still work while the app is open.'
          />
        )
      default:
        return (
          <Row
            icon={<BellOff className='h-4 w-4 text-muted-foreground' />}
            title='Background alerts not supported'
            text='This browser cannot receive push alerts. Use Chrome on Android or Safari on iPhone.'
          />
        )
    }
  })()

  const installRow = showInstall ? (
    pwa.canPromptInstall ? (
      <Row
        icon={<Download className='h-4 w-4 text-primary' />}
        title='Install NetPack Rider'
        text='Adds the app to your home screen. Opens full screen, like the old APK.'
        action={
          <SmallButton onClick={handleInstall} primary>
            Install
          </SmallButton>
        }
      />
    ) : (
      <Row
        icon={<Smartphone className='h-4 w-4 text-primary' />}
        title='Add to Home Screen'
        text={
          <span>
            In Safari tap <Share className='inline h-3.5 w-3.5 -mt-0.5' /> <strong>Share</strong>, then{' '}
            <PlusSquare className='inline h-3.5 w-3.5 -mt-0.5' /> <strong>Add to Home Screen</strong>.
          </span>
        }
      />
    )
  ) : variant === 'panel' ? (
    <Row
      icon={<Smartphone className='h-4 w-4 text-emerald-500' />}
      title={pwa.installed ? 'Installed app' : 'Running in the browser'}
      text={
        pwa.installed
          ? 'You are using the installed NetPack Rider app.'
          : 'Open this page in Chrome (Android) or Safari (iPhone) to install it.'
      }
    />
  ) : null

  const rows = (
    <div className='space-y-2.5'>
      {installRow}
      {pushRow}
    </div>
  )

  if (variant === 'panel') return rows

  return (
    <div className='relative p-3 rounded-xl bg-card border border-primary/30 shadow-sm'>
      {onDismiss && (
        <button
          onClick={onDismiss}
          className='absolute top-2 right-2 p-1 rounded-md text-muted-foreground hover:text-foreground cursor-pointer'
          aria-label='Hide'
        >
          <X className='h-3.5 w-3.5' />
        </button>
      )}
      <div className='text-[11px] font-black uppercase tracking-wider text-primary mb-2'>Set up the rider app</div>
      {rows}
    </div>
  )
}

function Row({
  icon,
  title,
  text,
  action,
}: {
  icon: React.ReactNode
  title: string
  text: React.ReactNode
  action?: React.ReactNode
}) {
  return (
    <div className='flex items-start gap-2.5'>
      <div className='mt-0.5 p-1.5 rounded-lg bg-muted shrink-0'>{icon}</div>
      <div className='min-w-0 flex-1'>
        <div className='text-xs font-bold text-foreground'>{title}</div>
        <div className='text-[11px] text-muted-foreground leading-snug'>{text}</div>
      </div>
      {action && <div className='shrink-0 self-center'>{action}</div>}
    </div>
  )
}

function SmallButton({
  children,
  onClick,
  disabled,
  primary,
}: {
  children: React.ReactNode
  onClick: () => void
  disabled?: boolean
  primary?: boolean
}) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      className={`px-3 py-1.5 rounded-lg text-[11px] font-bold transition-all cursor-pointer disabled:opacity-60 ${
        primary
          ? 'bg-primary text-primary-foreground hover:bg-primary/90'
          : 'bg-muted text-foreground hover:bg-muted/70 border border-border'
      }`}
    >
      {children}
    </button>
  )
}
