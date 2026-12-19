import { useState } from 'react'
import { Loader2, MessageCircle, Play, Smartphone } from 'lucide-react'
import { SERVER_URL } from '@/constants/endpoint'
import { COUNTRIES } from '@/features/pwa/countries'
import { LANDING_CONFIG } from '../config'
import { APP_LINKS, HERO } from '../content'
import { StoreBadge } from '../components/store-badge'

const DESTINATIONS = COUNTRIES.filter((c) => c !== 'Nepal')

interface Breakdown {
  baseRate?: number
  tiaCharge?: number
  customCharge?: number
  additionalBoxRate?: number
  numberOfBoxes?: number
}

type Quote =
  | {
      kind: 'price'
      total: number
      weight: number
      chargeable: number
      boxes: number
      dest: string
      breakdown?: Breakdown
    }
  | { kind: 'unavailable'; weight: number; dest: string }

const npr = (n: number) => `NPR ${Math.round(n).toLocaleString()}`

/** App store link for this device: App Store on iPhone/iPad, Play Store otherwise. */
function appLink() {
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent)
  const preferred = ios ? APP_LINKS.appStore : APP_LINKS.playStore
  return (
    preferred ||
    APP_LINKS.playStore ||
    APP_LINKS.appStore ||
    'https://play.google.com/store/search?q=NetPack%20Logistic&c=apps'
  )
}

export function HeroSection() {
  const [dest, setDest] = useState('United Kingdom')
  const [weight, setWeight] = useState('')
  const [loading, setLoading] = useState(false)
  const [quote, setQuote] = useState<Quote | null>(null)
  const [error, setError] = useState('')

  const getPrice = async (e: React.FormEvent) => {
    e.preventDefault()
    const wt = parseFloat(weight)
    if (!dest) return setError('Choose where the parcel is going.')
    if (!(wt > 0)) return setError('Enter the parcel weight in kg.')
    setError('')
    setLoading(true)
    try {
      const res = await fetch(`${SERVER_URL}/api/rate/rate-calculator`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ weight: wt, destination: dest }),
      })
      const data = res.ok ? await res.json() : null
      if (data && typeof data.totalRate === 'number' && data.totalRate > 0) {
        setQuote({
          kind: 'price',
          total: data.totalRate,
          weight: wt,
          chargeable: data.chargeableWeight ?? wt,
          boxes: data.numberOfBoxes ?? 1,
          dest: data.destination || dest,
          breakdown: data.breakdown,
        })
      } else {
        setQuote({ kind: 'unavailable', weight: wt, dest })
      }
    } catch {
      setQuote({ kind: 'unavailable', weight: wt, dest })
    } finally {
      setLoading(false)
    }
  }

  const whatsappText = quote
    ? quote.kind === 'price'
      ? `Hi NetPack, I checked the price for ${quote.weight} kg to ${quote.dest} (${npr(quote.total)}). I would like to book a pickup.`
      : `Hi NetPack, I would like a price for ${quote.weight} kg to ${quote.dest}.`
    : LANDING_CONFIG.whatsapp.defaultMessage
  const whatsappUrl = `https://wa.me/${LANDING_CONFIG.whatsapp.phone}?text=${encodeURIComponent(whatsappText)}`

  const b = quote?.kind === 'price' ? quote.breakdown : undefined
  const rows: [string, number | undefined][] = b
    ? [
        ['Freight', b.baseRate],
        ['TIA airport charge', b.tiaCharge],
        [`Customs clearance${b.numberOfBoxes && b.numberOfBoxes > 1 ? ` (${b.numberOfBoxes} boxes)` : ''}`, b.customCharge],
        ['Extra box charge', b.additionalBoxRate],
      ]
    : []

  return (
    <section id='top' className='border-b border-slate-200 bg-slate-50'>
      <div className='mx-auto flex max-w-6xl flex-wrap items-center gap-10 px-4 pt-12 pb-16 sm:px-6 md:pt-16 md:pb-20 lg:gap-16'>
        <div className='flex min-w-0 flex-[1_1_420px] flex-col gap-5'>
          <span className='self-start rounded-full bg-[#E6F0FA] px-3 py-1.5 text-sm font-semibold text-[#0052A3]'>
            {HERO.badge}
          </span>
          <h1 className='font-manrope text-4xl leading-[1.05] font-extrabold tracking-tight text-[#0D1B2A] sm:text-5xl lg:text-6xl'>
            {HERO.title}
          </h1>
          <p className='max-w-xl text-lg leading-relaxed text-slate-600 sm:text-xl'>{HERO.text}</p>
          {(APP_LINKS.appStore || APP_LINKS.playStore) && (
            <div className='flex flex-wrap gap-3 pt-1'>
              {APP_LINKS.appStore && (
                <StoreBadge href={APP_LINKS.appStore} small='Download on the' big='App Store' icon={<Smartphone className='h-5 w-5' />} />
              )}
              {APP_LINKS.playStore && (
                <StoreBadge href={APP_LINKS.playStore} small='Get it on' big='Google Play' icon={<Play className='h-5 w-5' />} />
              )}
            </div>
          )}
        </div>

        <form
          id='quote'
          onSubmit={getPrice}
          aria-label='Get a price'
          className='flex min-w-0 flex-[1_1_400px] scroll-mt-24 flex-col gap-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_10px_30px_rgba(15,23,42,0.06)] sm:p-6'
        >
          <h2 className='font-manrope text-xl font-extrabold text-[#0D1B2A]'>Check your price</h2>
          <div className='flex flex-wrap items-end gap-3'>
            <label className='flex flex-[2_1_200px] flex-col gap-1.5 text-sm font-semibold text-slate-700'>
              Sending to
              <select
                value={dest}
                onChange={(e) => {
                  setDest(e.target.value)
                  setQuote(null)
                }}
                className='h-12 rounded-lg border border-slate-300 bg-white px-3 font-medium text-slate-900 focus:border-[#0066CC] focus:outline-none'
              >
                {DESTINATIONS.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </label>
            <label className='flex flex-[1_1_110px] flex-col gap-1.5 text-sm font-semibold text-slate-700'>
              Weight (kg)
              <input
                type='number'
                inputMode='decimal'
                min='0.1'
                step='0.1'
                value={weight}
                onChange={(e) => {
                  setWeight(e.target.value)
                  setQuote(null)
                }}
                placeholder='2.5'
                className='h-12 rounded-lg border border-slate-300 px-3 font-medium text-slate-900 focus:border-[#0066CC] focus:outline-none'
              />
            </label>
          </div>
          <button
            type='submit'
            disabled={loading}
            className='flex h-12 items-center justify-center gap-2 rounded-lg bg-[#0066CC] font-semibold text-white transition hover:bg-[#0052A3] disabled:opacity-70'
          >
            {loading && <Loader2 className='h-4 w-4 animate-spin' />}
            Get price
          </button>

          {error && <p className='text-sm text-red-700'>{error}</p>}

          {quote && (
            <div className='animate-in fade-in flex flex-col gap-4 rounded-xl bg-[#F0F6FC] p-4 duration-300'>
              {quote.kind === 'price' ? (
                <>
                  <div className='flex flex-col gap-0.5'>
                    <span className='text-sm font-semibold text-[#0052A3]'>
                      Estimated price to {quote.dest}
                    </span>
                    <span className='font-manrope text-3xl font-extrabold text-[#0D1B2A]'>{npr(quote.total)}</span>
                    <span className='text-[13px] text-slate-600'>
                      {quote.weight} kg
                      {quote.chargeable !== quote.weight ? ` (charged as ${quote.chargeable} kg)` : ''}
                      {quote.boxes > 1 ? ` · ${quote.boxes} boxes` : ''}
                    </span>
                  </div>
                  {rows.length > 0 && (
                    <dl className='flex flex-col gap-2 border-t border-[#0066CC]/15 pt-3 text-[15px]'>
                      {rows
                        .filter(([, v]) => typeof v === 'number' && v > 0)
                        .map(([label, v]) => (
                          <div key={label} className='flex justify-between gap-4'>
                            <dt className='text-slate-600'>{label}</dt>
                            <dd className='font-medium text-slate-900 tabular-nums'>{npr(v as number)}</dd>
                          </div>
                        ))}
                      <div className='flex justify-between gap-4 border-t border-[#0066CC]/15 pt-2 font-semibold'>
                        <dt className='text-slate-900'>Total</dt>
                        <dd className='text-[#0D1B2A] tabular-nums'>{npr(quote.total)}</dd>
                      </div>
                    </dl>
                  )}
                  <p className='text-[13px] text-slate-500'>
                    Free pickup in Kathmandu Valley. The final price is confirmed when we weigh your parcel.
                  </p>
                </>
              ) : (
                <div className='flex flex-col gap-0.5'>
                  <span className='text-sm font-semibold text-[#0052A3]'>
                    Price on request for {quote.weight} kg to {quote.dest}
                  </span>
                  <span className='text-[15px] text-slate-700'>
                    We don&apos;t have an online price for this yet. Message us on WhatsApp and we&apos;ll reply with one.
                  </span>
                </div>
              )}
              <div className='flex flex-wrap gap-2.5'>
                <a
                  href={whatsappUrl}
                  target='_blank'
                  rel='noopener noreferrer'
                  className='flex h-12 flex-[1_1_160px] items-center justify-center gap-2 rounded-lg bg-[#075E54] px-4 font-semibold text-white transition hover:bg-[#064C44]'
                >
                  <MessageCircle className='h-5 w-5' />
                  WhatsApp
                </a>
                <a
                  href={appLink()}
                  target='_blank'
                  rel='noopener noreferrer'
                  className='flex h-12 flex-[1_1_160px] items-center justify-center gap-2 rounded-lg border border-[#0066CC] bg-white px-4 font-semibold text-[#0066CC] transition hover:bg-[#0066CC]/5'
                >
                  <Smartphone className='h-5 w-5' />
                  Get our app
                </a>
              </div>
            </div>
          )}
        </form>
      </div>
    </section>
  )
}
