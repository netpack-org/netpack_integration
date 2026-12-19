import { useEffect, useState } from 'react'
import { Menu, Play, Smartphone, X } from 'lucide-react'
import { isAuthenticated } from '@/lib/auth'
import { LANDING_CONFIG } from './config'
import { APP_LINKS, FACTS, SERVICES } from './content'
import { StoreBadge } from './components/store-badge'
import { ContactSection } from './sections/ContactSection'
import { HeroSection } from './sections/HeroSection'
import { JourneySection } from './sections/JourneySection'
import { TrackSection } from './sections/TrackSection'

const NAV = [
  { id: 'journey', label: 'How it works' },
  { id: 'services', label: 'Services' },
  { id: 'tracking', label: 'Track' },
  { id: 'contact', label: 'Contact' },
]

function scrollToId(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

export default function LandingPage() {
  const [menuOpen, setMenuOpen] = useState(false)
  const [isAuth, setIsAuth] = useState(false)
  const [trackPrefill, setTrackPrefill] = useState('')

  useEffect(() => {
    document.title = 'NetPack Logistic | Courier & international shipping from Nepal'
    setIsAuth(isAuthenticated())

    // Old and shared links: /?track=CODE (also ?q= / ?hawb=) and #tracking, #quote, #contact
    const params = new URLSearchParams(window.location.search)
    const code = (params.get('track') || params.get('q') || params.get('hawb') || '').trim()
    if (code) {
      setTrackPrefill(code)
      setTimeout(() => scrollToId('tracking'), 300)
    } else if (window.location.hash) {
      const id = window.location.hash.slice(1)
      setTimeout(() => scrollToId(id), 300)
    }
  }, [])

  const go = (id: string) => {
    setMenuOpen(false)
    scrollToId(id)
  }

  const showApps = Boolean(APP_LINKS.appStore || APP_LINKS.playStore)

  return (
    <div className='min-h-screen bg-white font-inter text-slate-900 antialiased selection:bg-[#0066CC] selection:text-white'>
      <header className='sticky top-0 z-40 border-b border-slate-200 bg-white/95 backdrop-blur'>
        <div className='mx-auto flex max-w-6xl items-center gap-4 px-4 py-3 sm:px-6'>
          <a
            href='/'
            onClick={(e) => {
              e.preventDefault()
              window.scrollTo({ top: 0, behavior: 'smooth' })
            }}
            className='min-w-0 shrink'
          >
            <img src='/alzlogo.png' alt='NetPack Logistic' className='h-7 w-auto max-w-full object-contain sm:h-9' />
          </a>

          <nav aria-label='Main' className='hidden flex-1 justify-center gap-7 text-[15px] font-medium md:flex'>
            {NAV.map((n) => (
              <button key={n.id} type='button' onClick={() => go(n.id)} className='text-slate-700 hover:text-[#0066CC]'>
                {n.label}
              </button>
            ))}
          </nav>

          <div className='ml-auto flex shrink-0 items-center gap-2 md:ml-0'>
            <a
              href={isAuth ? '/dashboard' : '/sign-in'}
              className='hidden px-2 py-2 text-[15px] font-medium text-slate-600 hover:text-slate-900 md:block'
            >
              {isAuth ? 'Dashboard' : 'Staff login'}
            </a>
            <button
              type='button'
              onClick={() => go('quote')}
              className='rounded-lg bg-[#0066CC] px-4 py-2.5 text-[15px] font-semibold text-white transition hover:bg-[#0052A3]'
            >
              Get a price
            </button>
            <button
              type='button'
              onClick={() => setMenuOpen((o) => !o)}
              aria-label={menuOpen ? 'Close menu' : 'Open menu'}
              aria-expanded={menuOpen}
              className='flex h-11 w-11 items-center justify-center rounded-lg text-slate-700 hover:bg-slate-100 md:hidden'
            >
              {menuOpen ? <X className='h-6 w-6' /> : <Menu className='h-6 w-6' />}
            </button>
          </div>
        </div>
        {menuOpen && (
          <nav aria-label='Mobile' className='flex flex-col border-t border-slate-200 bg-white px-4 py-2 md:hidden'>
            {NAV.map((n) => (
              <button
                key={n.id}
                type='button'
                onClick={() => go(n.id)}
                className='border-b border-slate-100 py-3.5 text-left text-base font-medium text-slate-800'
              >
                {n.label}
              </button>
            ))}
            <a href={isAuth ? '/dashboard' : '/sign-in'} className='py-3.5 text-base font-medium text-slate-600'>
              {isAuth ? 'Dashboard' : 'Staff login'}
            </a>
          </nav>
        )}
      </header>

      <main>
        <HeroSection />

        <section aria-label='Why NetPack' className='border-b border-slate-200'>
          <div className='mx-auto grid max-w-6xl grid-cols-2 gap-5 px-4 py-7 sm:px-6 lg:grid-cols-4'>
            {FACTS.map((f) => (
              <div key={f.small} className='flex flex-col gap-1'>
                <span className='font-manrope text-2xl font-extrabold text-[#0D1B2A]'>{f.big}</span>
                <span className='text-[15px] text-slate-600'>{f.small}</span>
              </div>
            ))}
          </div>
        </section>

        <JourneySection />

        <section id='services' className='mx-auto flex max-w-6xl scroll-mt-20 flex-col gap-9 px-4 py-16 sm:px-6 md:py-20'>
          <div className='flex max-w-2xl flex-col gap-2.5'>
            <h2 className='font-manrope text-3xl font-extrabold tracking-tight text-[#0D1B2A] md:text-4xl'>What we ship</h2>
            <p className='text-lg leading-relaxed text-slate-600'>From a single document to a pallet of handicrafts.</p>
          </div>
          <div className='grid gap-5 sm:grid-cols-2 lg:grid-cols-4'>
            {SERVICES.map(({ title, text, icon: Icon }) => (
              <div key={title} className='flex flex-col gap-2.5 rounded-2xl bg-slate-50 p-6'>
                <Icon className='h-7 w-7 text-[#FF7A1A]' />
                <h3 className='font-manrope text-lg font-bold text-[#0D1B2A]'>{title}</h3>
                <p className='text-[15px] leading-relaxed text-slate-600'>{text}</p>
              </div>
            ))}
          </div>
        </section>

        <TrackSection prefill={trackPrefill} />

        {showApps && (
          <section aria-label='Mobile app' className='mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-6 px-4 py-16 sm:px-6'>
            <div className='flex flex-[1_1_420px] flex-col gap-2'>
              <h2 className='font-manrope text-2xl font-extrabold tracking-tight text-[#0D1B2A] md:text-3xl'>
                Book and track from your phone
              </h2>
              <p className='text-[17px] text-slate-600'>
                Get prices, request a pickup and follow every parcel in the NetPack app.
              </p>
            </div>
            <div className='flex flex-wrap gap-3'>
              {APP_LINKS.appStore && (
                <StoreBadge href={APP_LINKS.appStore} small='Download on the' big='App Store' icon={<Smartphone className='h-5 w-5' />} />
              )}
              {APP_LINKS.playStore && (
                <StoreBadge href={APP_LINKS.playStore} small='Get it on' big='Google Play' icon={<Play className='h-5 w-5' />} />
              )}
            </div>
          </section>
        )}

        <ContactSection />
      </main>

      <footer className='bg-[#0D1B2A] text-slate-300'>
        <div className='mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-8 gap-y-4 px-4 py-8 text-sm sm:px-6'>
          <span>
            © {new Date().getFullYear()} {LANDING_CONFIG.legalName}, {LANDING_CONFIG.contact.address}
          </span>
          {showApps && (
            <div className='flex flex-wrap gap-2' aria-label='Get the NetPack app'>
              {APP_LINKS.appStore && (
                <StoreBadge compact href={APP_LINKS.appStore} small='Download on the' big='App Store' icon={<Smartphone className='h-4 w-4' />} />
              )}
              {APP_LINKS.playStore && (
                <StoreBadge compact href={APP_LINKS.playStore} small='Get it on' big='Google Play' icon={<Play className='h-4 w-4' />} />
              )}
            </div>
          )}
          <div className='flex flex-wrap gap-5'>
            {LANDING_CONFIG.socials.map((s) => (
              <a key={s.name} href={s.url} target='_blank' rel='noopener noreferrer' className='hover:text-white'>
                {s.name}
              </a>
            ))}
            <a href={isAuth ? '/dashboard' : '/sign-in'} className='hover:text-white'>
              {isAuth ? 'Dashboard' : 'Staff login'}
            </a>
          </div>
        </div>
      </footer>
    </div>
  )
}
