import { useEffect, useState } from 'react'
import { AlertCircle, Loader2, MapPin, Search } from 'lucide-react'
import { fetchTracking, type TrackingResult } from '../components/TrackingWidget'

export function TrackSection({ prefill }: { prefill: string }) {
  const [code, setCode] = useState(prefill)
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<TrackingResult | null>(null)

  const run = async (value: string) => {
    const q = value.trim()
    if (!q) return
    setLoading(true)
    try {
      setResult(await fetchTracking(q))
    } finally {
      setLoading(false)
    }
  }

  // A link like /?track=NP123 fills the box and looks it up straight away.
  useEffect(() => {
    if (prefill) {
      setCode(prefill)
      run(prefill)
    }
  }, [prefill])

  return (
    <section id='tracking' className='scroll-mt-20 bg-[#0D1B2A] text-white'>
      <div className='mx-auto flex max-w-6xl flex-col gap-8 px-4 py-14 sm:px-6 md:py-16'>
        <div className='flex flex-wrap items-center justify-between gap-7'>
          <div className='flex flex-[1_1_360px] flex-col gap-2'>
            <h2 className='font-manrope text-3xl font-extrabold tracking-tight md:text-4xl'>Track your parcel</h2>
            <p className='text-[17px] text-slate-300'>Enter the tracking number from your receipt or SMS.</p>
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault()
              run(code)
            }}
            aria-label='Track a parcel'
            className='flex flex-[1_1_420px] flex-wrap gap-2.5'
          >
            <label className='flex flex-[1_1_220px]'>
              <span className='sr-only'>Tracking number</span>
              <input
                value={code}
                onChange={(e) => setCode(e.target.value)}
                placeholder='e.g. NP-KZWK-GPAX'
                className='h-[52px] w-full rounded-lg border-0 bg-white px-4 text-base text-slate-900 uppercase placeholder:normal-case focus:ring-2 focus:ring-[#FF7A1A] focus:outline-none'
              />
            </label>
            <button
              type='submit'
              disabled={loading || !code.trim()}
              className='flex h-[52px] items-center gap-2 rounded-lg bg-[#0066CC] px-6 font-semibold text-white transition hover:bg-[#0052A3] disabled:opacity-60'
            >
              {loading ? <Loader2 className='h-4 w-4 animate-spin' /> : <Search className='h-4 w-4' />}
              Track
            </button>
          </form>
        </div>

        {result && !result.found && (
          <div className='flex items-start gap-3 rounded-xl bg-white/10 px-4 py-3.5 text-[15px] text-slate-100'>
            <AlertCircle className='mt-0.5 h-5 w-5 shrink-0 text-[#FFB27A]' />
            <span>{result.message || `No shipment found for ${result.trackingNumber}.`}</span>
          </div>
        )}

        {result?.found && (
          <div className='rounded-2xl bg-white p-5 text-slate-900 sm:p-7'>
            <div className='flex flex-wrap items-start justify-between gap-4 border-b border-slate-200 pb-5'>
              <div className='flex flex-col gap-1'>
                <span className='text-sm text-slate-500'>Tracking number</span>
                <span className='font-manrope text-xl font-extrabold break-all'>{result.trackingNumber}</span>
              </div>
              <span className='rounded-full bg-[#E6F0FA] px-3 py-1.5 text-sm font-semibold text-[#0052A3] capitalize'>
                {(result.status || 'In transit').replace(/_/g, ' ').toLowerCase()}
              </span>
            </div>
            <div className='grid gap-4 border-b border-slate-200 py-5 sm:grid-cols-3'>
              <Info label='From' value={result.origin} />
              <Info label='To' value={result.destination} />
              <Info label='Estimated delivery' value={result.estimatedDelivery || 'Not available yet'} />
            </div>
            {result.timeline && result.timeline.length > 0 ? (
              <ol className='flex flex-col gap-4 pt-5'>
                {result.timeline.map((t) => (
                  <li key={t.id} className='flex gap-3'>
                    <span
                      className={`mt-1 h-3.5 w-3.5 shrink-0 rounded-full border-2 ${
                        t.current ? 'border-[#0066CC] bg-[#0066CC]' : 'border-[#FF7A1A] bg-white'
                      }`}
                    />
                    <div className='flex min-w-0 flex-col gap-0.5'>
                      <span className={`font-semibold ${t.current ? 'text-[#0052A3]' : ''}`}>
                        {t.title}
                      </span>
                      <span className='flex flex-wrap items-center gap-x-3 text-sm text-slate-500'>
                        {t.location && (
                          <span className='flex items-center gap-1'>
                            <MapPin className='h-3.5 w-3.5' />
                            {t.location}
                          </span>
                        )}
                        {t.timestamp}
                      </span>
                    </div>
                  </li>
                ))}
              </ol>
            ) : (
              <p className='pt-5 text-slate-600'>Updates will appear here as your parcel moves.</p>
            )}
          </div>
        )}
      </div>
    </section>
  )
}

function Info({ label, value }: { label: string; value?: string }) {
  return (
    <div className='flex flex-col gap-0.5'>
      <span className='text-sm text-slate-500'>{label}</span>
      <span className='font-medium'>{value || '—'}</span>
    </div>
  )
}
