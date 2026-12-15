<script setup lang="ts">
const paths: Record<string, string> = {
  overview: 'M4 18V9m6 9V4m6 14v-7m5 7H2',
  cross: 'M4 7h11m0 0-3-3m3 3-3 3M20 17H9m0 0 3-3m-3 3 3 3',
  workbench: 'M4 4h16v16H4zM4 10h16M10 10v10',
  studio: 'M4 19h16M6 16l4-5 4 3 5-7M15 7h4v4',
  operations: 'M12 3v4m0 10v4M3 12h4m10 0h4M5.6 5.6l2.8 2.8m7.2 7.2 2.8 2.8m0-12.8-2.8 2.8m-7.2 7.2-2.8 2.8M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
  settings: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8Zm7 4-2 1-1 3 2 2-2 2-3-1-2 2-1-3-3-1 1-3-2-2 2-2 3 1 2-2 1 3 3 1-1 3 2 2Z',
  plus: 'M12 5v14M5 12h14',
  refresh: 'M20 7v5h-5M4 17v-5h5M6.1 8a7 7 0 0 1 11.8-1L20 12M4 12l2.1 5a7 7 0 0 0 11.8-1',
  search: 'M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14Zm5 2 4-4',
  chevron: 'm9 5 7 7-7 7',
  down: 'm6 9 6 6 6-6',
  download: 'M12 3v12m0 0 5-5m-5 5-5-5M4 20h16',
  play: 'm8 5 11 7-11 7V5Z',
  sync: 'M4 8h13l-3-3m3 3-3 3M20 16H7l3 3m-3-3 3-3',
  trash: 'M4 7h16M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5m4-5v5',
  close: 'm6 6 12 12M18 6 6 18',
  check: 'm5 12 4 4L19 6',
  arrowUp: 'M12 19V5m0 0-6 6m6-6 6 6',
  arrowDown: 'M12 5v14m0 0 6-6m-6 6-6-6',
  info: 'M12 11v6m0-10v.1M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  calendar: 'M4 6h16v14H4zM8 3v5m8-5v5M4 10h16',
  clock: 'M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  file: 'M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6',
  image: 'M4 5h16v14H4zM8 15l3-4 3 3 2-2 3 4M15 9h.01',
  external: 'M14 4h6v6m0-6-9 9M18 13v7H4V6h7',
  database: 'M4 6c0-2 16-2 16 0s-16 2-16 0Zm0 0v12c0 2 16 2 16 0V6M4 12c0 2 16 2 16 0',
  moon: 'M20 15a8 8 0 0 1-11-11 8 8 0 1 0 11 11Z',
  link: 'M9 15l6-6M8.5 6.5 6 9a3.5 3.5 0 0 0 5 5l1.5-1.5M15.5 17.5 18 15a3.5 3.5 0 0 0-5-5l-1.5 1.5',
}
withDefaults(defineProps<{ name: string; size?: number }>(), { size: 20 })
</script>

<template>
  <svg :width="size" :height="size" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path :d="paths[name] || paths.overview" />
  </svg>
</template>
