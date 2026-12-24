import type { ReactNode } from 'react'

const paths: Record<string, ReactNode> = {
  home: <><path d="M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z" /></>,
  tasks: <><rect x="4" y="4" width="16" height="16" rx="5" /><path d="M8.5 12l2.5 2.5 4.5-5" /></>,
  path: <><circle cx="6" cy="18" r="2" /><circle cx="18" cy="6" r="2" /><path d="M8 18h7a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h7" /></>,
  stats: <><path d="M6 20v-6M12 20V5M18 20v-9" /></>,
  achievements: <><circle cx="12" cy="9" r="5" /><path d="M8.5 13l-1.5 7 5-2.5 5 2.5-1.5-7" /></>,
  library: <><path d="M5 4h4v16H5zM10 4h4v16h-4zM15.5 5l3.5-1 2 15-3.5 1z" /></>,
  settings: <><path d="M4 7h10M18 7h2M4 17h4M12 17h8" /><circle cx="16" cy="7" r="2" /><circle cx="10" cy="17" r="2" /></>,
  diary: <><path d="M1.8 4v4.2a1.7 1.7 0 0 0 3.4 0V4M3.5 9.9V20M21.6 20V4c-2.3 1.7-3.1 5-3.1 9.2h3.1" /><circle cx="11.9" cy="12" r="3.3" /></>,
  refresh: <><path d="M20 11a8 8 0 1 0-2.3 5.7" /><path d="M20 4v7h-7" /></>,
  chevron: <><path d="M6 9l6 6 6-6" /></>,
  'chevron-right': <><path d="M9 6l6 6-6 6" /></>,
  back: <><path d="M15 6l-6 6 6 6" /></>,
  check: <><path d="M5 12.5l4.5 4.5L19 7.5" /></>,
  external: <><path d="M7 17L17 7M9 7h8v8" /></>,
  edit: <><path d="M4 20h4L19 9l-4-4L4 16z" /></>,
  pin: <><path fill="currentColor" stroke="none" d="M12 2a7 7 0 0 0-7 7c0 5 7 13 7 13s7-8 7-13a7 7 0 0 0-7-7zm0 9.5A2.5 2.5 0 1 1 12 6.5a2.5 2.5 0 0 1 0 5z" /></>,
  bell: <><path fill="currentColor" stroke="none" d="M12 2a1.5 1.5 0 0 1 1.5 1.5v.6A6.5 6.5 0 0 1 18.5 10.5v3.8l1.7 2.6a1 1 0 0 1-.84 1.55H4.64a1 1 0 0 1-.84-1.55l1.7-2.6v-3.8A6.5 6.5 0 0 1 10.5 4.1v-.6A1.5 1.5 0 0 1 12 2zm-2.5 17.5h5a2.5 2.5 0 0 1-5 0z" /></>,
  arrow: <><path d="M5 12h14M13 6l6 6-6 6" /></>,
}

export type IconName = keyof typeof paths

export function Icon({ name, className, strokeWidth = 2 }: { name: string; className?: string; strokeWidth?: number }) {
  return (
    <svg className={className} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={strokeWidth}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      {paths[name]}
    </svg>
  )
}
