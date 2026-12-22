const color = (name) => `rgb(var(--${name}) / <alpha-value>)`;

/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  // 旧版自带元素样式与 .container；不注入 reset 或同名布局。
  important: '[data-gga]',
  corePlugins: { preflight: false, container: false },
  theme: {
    extend: {
      colors: {
        canvas: color('canvas'),
        panel: color('panel'),
        raised: color('raised'),
        ink: color('ink'),
        muted: color('muted'),
        line: color('line'),
        highlight: color('highlight'),
        scrim: color('scrim'),
        accent: color('accent'),
        'accent-sky': color('accent-sky'),
        'accent-lilac': color('accent-lilac'),
        sakura: color('accent-sakura'),
        'on-accent': color('on-accent'),
        focus: color('focus'),
        state: color('state'),
        idle: color('idle'),
        working: color('working'),
        needs_you: color('needs-you'),
        blocked: color('blocked'),
        done: color('done'),
      },
      backgroundColor: {
        glass: 'var(--glass-bg)',
        readable: 'var(--text-backdrop)',
      },
      fontFamily: { ui: ['var(--font-ui)'], code: ['var(--font-code)'] },
      fontSize: {
        title: ['var(--type-title)', '1.35'],
        heading: ['var(--type-heading)', '1.4'],
        body: ['var(--type-body)', '1.6'],
        meta: ['var(--type-meta)', '1.5'],
      },
      spacing: {
        rail: 'var(--rail-width)',
        agent: 'var(--agent-width)',
        topbar: 'var(--topbar-height)',
      },
      borderRadius: {
        control: 'var(--radius-control)',
        cover: 'var(--radius-cover)',
        panel: 'var(--radius-panel)',
      },
      boxShadow: { panel: 'var(--shadow-panel)', cover: 'var(--shadow-cover)' },
      blur: { wallpaper: 'var(--bg-blur)' },
      backdropBlur: {
        glass: 'var(--glass-blur)',
        subtle: 'var(--glass-blur-subtle)',
        overlay: 'var(--glass-blur-overlay)',
      },
      transitionDuration: {
        fast: 'var(--motion-fast)',
        panel: 'var(--motion-panel)',
        nav: 'var(--motion-nav)',
      },
      transitionTimingFunction: { spring: 'var(--ease-spring)', exit: 'var(--ease-exit)' },
      scale: { press: 'var(--press-scale)' },
      translate: { lift: 'var(--lift)' },
      screens: { compact: '760px', desk: '1040px', wide: '1360px' },
    },
  },
};
