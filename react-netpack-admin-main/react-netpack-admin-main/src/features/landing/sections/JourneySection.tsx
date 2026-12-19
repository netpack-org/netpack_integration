import { useEffect, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, Pause, Play } from 'lucide-react'
import { JOURNEY } from '../content'

const LAST = JOURNEY.length - 1

export function JourneySection() {
  const [step, setStep] = useState(0)
  const [playing, setPlaying] = useState(false)
  const timer = useRef<number | undefined>(undefined)

  useEffect(() => {
    if (!playing) return
    timer.current = window.setInterval(() => {
      setStep((s) => {
        if (s >= LAST) {
          setPlaying(false)
          return s
        }
        return s + 1
      })
    }, 2600)
    return () => window.clearInterval(timer.current)
  }, [playing])

  const go = (n: number) => {
    setPlaying(false)
    setStep((n + JOURNEY.length) % JOURNEY.length)
  }

  const togglePlay = () => {
    if (playing) {
      setPlaying(false)
      return
    }
    if (step === LAST) setStep(0)
    setPlaying(true)
  }

  const cur = JOURNEY[step]
  const CurIcon = cur.icon
  // the line runs between the centres of the first and last stop
  const lineInset = 100 / JOURNEY.length / 2
  const progress = (step / LAST) * (100 - lineInset * 2)

  return (
    <section id='journey' className='scroll-mt-20 border-b border-slate-200 bg-slate-50'>
      <div className='mx-auto flex max-w-6xl flex-col gap-8 px-4 py-16 sm:px-6 md:py-20'>
        <div className='flex flex-wrap items-end justify-between gap-4'>
          <div className='flex max-w-2xl flex-col gap-2.5'>
            <h2 className='font-manrope text-3xl font-extrabold tracking-tight text-[#0D1B2A] md:text-4xl'>
              Your parcel&apos;s journey
            </h2>
            <p className='text-lg leading-relaxed text-slate-600'>
              From your door in Kathmandu to the door abroad, in six steps. Tap a step to see what happens.
            </p>
          </div>
          <button
            type='button'
            onClick={togglePlay}
            className='flex h-11 items-center gap-2 rounded-lg border border-[#0066CC] bg-white px-4 font-semibold text-[#0066CC] transition hover:bg-[#0066CC]/5'
          >
            {playing ? <Pause className='h-4 w-4' /> : <Play className='h-4 w-4' />}
            {playing ? 'Pause' : 'Play the journey'}
          </button>
        </div>

        <div className='relative'>
          <div
            aria-hidden='true'
            className='absolute top-5 h-1 sm:top-[22px] rounded-full bg-slate-200'
            style={{ left: `${lineInset}%`, right: `${lineInset}%` }}
          />
          <div
            aria-hidden='true'
            className='absolute top-5 h-1 sm:top-[22px] rounded-full bg-[#FF7A1A] transition-all duration-500'
            style={{ left: `${lineInset}%`, width: `${progress}%` }}
          />
          <div role='tablist' aria-label='Journey steps' className='relative grid grid-cols-6 gap-1'>
            {JOURNEY.map((st, k) => {
              const Icon = st.icon
              const done = k < step
              const active = k === step
              return (
                <button
                  key={st.short}
                  type='button'
                  role='tab'
                  aria-selected={active}
                  onClick={() => go(k)}
                  className='group flex min-w-0 flex-col items-center gap-2'
                >
                  <span
                    className={`flex h-11 w-11 items-center justify-center rounded-full border-2 sm:h-12 sm:w-12 transition-colors duration-300 ${
                      active
                        ? 'border-[#0066CC] bg-[#0066CC] text-white shadow-lg shadow-[#0066CC]/25'
                        : done
                          ? 'border-[#FF7A1A] bg-[#FF7A1A] text-white'
                          : 'border-slate-300 bg-white text-slate-500 group-hover:border-[#0066CC]'
                    }`}
                  >
                    <Icon className='h-5 w-5' />
                  </span>
                  <span
                    className={`text-center text-xs leading-tight font-semibold sm:text-sm ${
                      active ? 'text-[#0052A3]' : done ? 'text-slate-900' : 'text-slate-500'
                    }`}
                  >
                    {st.short}
                  </span>
                </button>
              )
            })}
          </div>
        </div>

        <div
          key={step}
          className='animate-in fade-in slide-in-from-bottom-2 flex flex-wrap gap-7 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm duration-300 sm:p-7'
        >
          <div className='flex min-w-0 flex-[1_1_340px] items-start gap-5'>
            <span className='flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl bg-[#0D1B2A] sm:h-[72px] sm:w-[72px]'>
              <CurIcon className='h-7 w-7 text-[#FF7A1A] sm:h-8 sm:w-8' />
            </span>
            <div className='flex min-w-0 flex-col gap-2'>
              <span className='text-sm font-semibold text-[#0052A3]'>
                Step {step + 1} of {JOURNEY.length} · {cur.when}
              </span>
              <h3 className='font-manrope text-2xl leading-tight font-extrabold text-[#0D1B2A]'>{cur.title}</h3>
              <p className='leading-relaxed text-slate-600'>{cur.text}</p>
            </div>
          </div>
          <div className='flex min-w-0 flex-[1_1_300px] flex-col gap-3'>
            <div className='flex flex-col gap-1 rounded-xl bg-[#F0F6FC] px-4 py-3.5'>
              <span className='text-[13px] font-semibold text-[#0052A3]'>What we do</span>
              <span className='text-[15px] leading-normal text-slate-900'>{cur.we}</span>
            </div>
            <div className='flex flex-col gap-1 rounded-xl bg-[#FFF4EB] px-4 py-3.5'>
              <span className='text-[13px] font-semibold text-[#9A3D00]'>What you do</span>
              <span className='text-[15px] leading-normal text-slate-900'>{cur.you}</span>
            </div>
            <div className='flex justify-end gap-2.5'>
              <button
                type='button'
                onClick={() => go(step - 1)}
                aria-label='Previous step'
                className='flex h-11 w-11 items-center justify-center rounded-lg border border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
              >
                <ChevronLeft className='h-5 w-5' />
              </button>
              <button
                type='button'
                onClick={() => go(step + 1)}
                aria-label='Next step'
                className='flex h-11 w-11 items-center justify-center rounded-lg bg-[#0066CC] text-white hover:bg-[#0052A3]'
              >
                <ChevronRight className='h-5 w-5' />
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
