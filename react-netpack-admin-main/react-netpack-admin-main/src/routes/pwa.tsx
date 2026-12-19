import { createFileRoute, redirect } from '@tanstack/react-router'

// The customer web app (/pwa) was retired: customers use the App Store / Play Store apps.
// Kept as a redirect so links in welcome emails already sent and old bookmarks still land somewhere.
// @ts-ignore
export const Route = createFileRoute('/pwa')({
  beforeLoad: () => {
    throw redirect({ to: '/', replace: true })
  },
})
