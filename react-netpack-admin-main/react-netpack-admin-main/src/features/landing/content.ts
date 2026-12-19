/**
 * Landing page copy. Edit text here without touching the layout.
 * Company contact details, WhatsApp number and socials live in ./config.ts.
 */
import type { LucideIcon } from 'lucide-react'
import {
  CheckCircle2,
  FileCheck2,
  Globe2,
  Package,
  PackageOpen,
  Plane,
  Truck,
  MapPin,
} from 'lucide-react'

export const HERO = {
  badge: 'Courier & cargo from Kathmandu',
  title: 'Send parcels from Nepal to anywhere in the world.',
  text: 'Free pickup across Kathmandu Valley. We weigh, pack, clear customs at TIA and track your parcel to the door.',
}

/** Short facts under the hero. Replace with your own verified figures. */
export const FACTS: { big: string; small: string }[] = [
  { big: '2,500+', small: 'parcels delivered' },
  { big: '45+', small: 'countries we ship to' },
  { big: 'Free', small: 'pickup in Kathmandu Valley' },
  { big: 'TIA', small: 'customs cleared in-house' },
]

export interface JourneyStage {
  short: string
  title: string
  when: string
  icon: LucideIcon
  text: string
  we: string
  you: string
}

/** "Your parcel's journey" steps. `when` values are typical timings; adjust to your real ones. */
export const JOURNEY: JourneyStage[] = [
  {
    short: 'Pickup',
    title: 'We pick it up from your door',
    when: 'Day 1',
    icon: Package,
    text: 'A NetPack rider comes to your home or shop anywhere in Kathmandu Valley, weighs the parcel in front of you and packs it safely.',
    we: 'Weigh, pack and label your parcel, and give you a receipt.',
    you: 'Hand over the parcel and tell us where it is going.',
  },
  {
    short: 'Customs',
    title: 'Export customs at TIA',
    when: 'Day 1–2',
    icon: FileCheck2,
    text: 'Our team prepares the export papers and clears your parcel through customs at Tribhuvan International Airport.',
    we: 'Prepare documents, pay TIA charges and clear export customs.',
    you: 'Nothing. We call you only if an invoice or ID is needed.',
  },
  {
    short: 'Flight',
    title: 'Your parcel takes off',
    when: 'Day 2',
    icon: Plane,
    text: 'Your parcel is loaded onto the flight to its destination country. Your tracking number now shows it in transit.',
    we: 'Book the flight and send you the tracking number.',
    you: 'Follow it with your tracking number on this site or the app.',
  },
  {
    short: 'Arrival',
    title: 'Arrives and clears import',
    when: 'Day 3',
    icon: Globe2,
    text: 'The parcel lands and our delivery partner clears it through import customs in the destination country.',
    we: 'Hand the parcel to our trusted partner abroad.',
    you: 'Make sure the receiver is ready to accept the parcel.',
  },
  {
    short: 'On the way',
    title: 'Out for delivery',
    when: 'Day 3–4',
    icon: Truck,
    text: 'A local courier is driving the parcel to the receiver’s address.',
    we: 'Keep the tracking page up to date.',
    you: 'Nothing to do. It is almost there.',
  },
  {
    short: 'Delivered',
    title: 'Delivered to the door',
    when: 'Day 4–5',
    icon: CheckCircle2,
    text: 'The receiver signs for the parcel and the tracking page shows it as delivered.',
    we: 'Confirm the delivery to you.',
    you: 'Tell your receiver to check it, and send your next parcel with us.',
  },
]

export const SERVICES: { title: string; text: string; icon: LucideIcon }[] = [
  {
    title: 'Express courier',
    text: 'Documents and small parcels to 45+ countries, door to door.',
    icon: PackageOpen,
  },
  {
    title: 'Cargo & air freight',
    text: 'Larger and commercial shipments, including handicraft exports.',
    icon: Plane,
  },
  {
    title: 'Customs clearance',
    text: 'We prepare the paperwork and clear export customs at TIA for you.',
    icon: FileCheck2,
  },
  {
    title: 'Pickup & packing',
    text: 'Free doorstep pickup across Kathmandu Valley, with packing on request.',
    icon: MapPin,
  },
]

/** Options for "I need help with" in the message form (sent as serviceInterest). */
export const HELP_TOPICS = [
  'Express courier',
  'Cargo & air freight',
  'Customs clearance',
  'Pickup in Kathmandu Valley',
  'Something else',
]

/**
 * Customer app store links. The "Book and track from your phone" section
 * only shows when at least one link is filled in.
 */
export const APP_LINKS = {
  appStore: 'https://apps.apple.com/us/app/netpack-logistics/id6819629154',
  playStore: 'https://play.google.com/store/apps/details?id=com.netpack.app',
}
