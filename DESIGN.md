---
name: Voxling
description: A drop of living glass resting on the Windows desktop; a voice-and-screen agent you talk to.
colors:
  brand-orange: "#FE5014"
  orange-light: "#C23F0C"
  orange-hover-light: "#A3340A"
  orange-dark: "#FE5014"
  orange-hover-dark: "#FF7038"
  orange-fill-top-light: "#C23F0C"
  orange-fill-bottom-light: "#A3340A"
  orange-fill-top-dark: "#FF7038"
  orange-fill-bottom-dark: "#FE5014"
  orange-allow-fill: "#A3340A"
  ink-stroke: "#FE5014"
  ink-stroke-core: "#FFE1D2"
  liquid-ember: "#E4470F"
  liquid-hot: "#FF7A2E"
  liquid-gold: "#FFC27A"
  liquid-amber: "#EFA514"
  state-amber: "#F5A524"
  state-amber-light: "#FFD27A"
  state-red: "#F26464"
  state-red-light: "#FF9A8A"
  state-green: "#34C77B"
  glass-milk: "#FAFBFF"
  glass-ink: "#0E1118"
  frosted-base-light: "#CED4E0"
  frosted-base-dark: "#767C8A"
  ink-text-light: "#15171A"
  ink-muted-light: "#4B5059"
  ink-accent-light: "#963210"
  ink-ok-light: "#0B5E30"
  ink-warn-light: "#7A4800"
  ink-danger-light: "#A61B1B"
  ink-text-dark: "#ECEEF2"
  ink-muted-dark: "#C9CED6"
  ink-accent-dark: "#FF8A5C"
  ink-ok-dark: "#3DD68A"
  ink-warn-dark: "#F5B341"
  ink-danger-dark: "#FF8A8A"
  ink-on-accent-light: "#FFFFFF"
  ink-on-accent-dark: "#0B0F1A"
  danger-fill-top-light: "#C43030"
  danger-fill-bottom-light: "#A52020"
  danger-fill-top-dark: "#C43030"
  danger-fill-bottom-dark: "#A52020"
typography:
  display:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "21pt"
    fontWeight: 600
  title:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "16pt"
    fontWeight: 600
  heading:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "12pt"
    fontWeight: 600
  lead:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "12pt"
    fontWeight: 400
  section:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "11.5pt"
    fontWeight: 600
  body:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "10.5pt"
    fontWeight: 400
  body-strong:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "10.5pt"
    fontWeight: 600
  caption:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "9.5pt"
    fontWeight: 400
  mono:
    fontFamily: "Cascadia Mono, Consolas, Courier New"
    fontSize: "9.5pt"
    fontWeight: 400
  overlay-caption:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "11pt"
    fontWeight: 500
  overlay-label:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "9.5pt"
    fontWeight: 500
  say-card:
    fontFamily: "Segoe UI Variable Text, Segoe UI Variable, Segoe UI, Arial"
    fontSize: "12pt"
    fontWeight: 400
rounded:
  control: "14px"
  card: "20px"
  window: "22px"
  orb: "28px"
  pane: "28px"
  menu-row: "12px"
  tooltip: "14px"
  capsule: "9999px"
spacing:
  "1": "4px"
  "2": "8px"
  "3": "12px"
  "4": "16px"
  "5": "20px"
  "6": "24px"
  "7": "32px"
  "8": "40px"
components:
  button-primary:
    backgroundColor: "{colors.orange-fill-bottom-light}"
    textColor: "{colors.ink-on-accent-light}"
    typography: "{typography.body-strong}"
    rounded: "{rounded.capsule}"
    padding: "0 18px"
    height: "34px"
  button-primary-dark:
    backgroundColor: "{colors.orange-fill-bottom-dark}"
    textColor: "{colors.ink-on-accent-dark}"
    typography: "{typography.body-strong}"
    rounded: "{rounded.capsule}"
    padding: "0 18px"
    height: "34px"
  button-secondary:
    textColor: "{colors.ink-text-light}"
    typography: "{typography.body}"
    rounded: "{rounded.capsule}"
    padding: "0 18px"
    height: "34px"
  button-stop:
    backgroundColor: "{colors.danger-fill-bottom-light}"
    textColor: "{colors.ink-on-accent-light}"
    typography: "{typography.body-strong}"
    rounded: "{rounded.capsule}"
    padding: "0 18px"
    height: "34px"
  button-ghost:
    textColor: "{colors.ink-muted-light}"
    typography: "{typography.body}"
    rounded: "{rounded.capsule}"
    padding: "0 18px"
    height: "34px"
  field:
    textColor: "{colors.ink-text-light}"
    typography: "{typography.body}"
    rounded: "{rounded.control}"
    height: "34px"
  toggle:
    backgroundColor: "{colors.orange-fill-bottom-light}"
    rounded: "{rounded.capsule}"
    width: "54px"
    height: "28px"
  nav-row:
    textColor: "{colors.ink-text-light}"
    typography: "{typography.body}"
    rounded: "{rounded.capsule}"
    height: "42px"
  menu-row:
    textColor: "{colors.ink-text-light}"
    typography: "{typography.body}"
    rounded: "{rounded.menu-row}"
    padding: "8px 40px 8px 36px"
  tooltip:
    textColor: "{colors.ink-text-light}"
    typography: "{typography.caption}"
    rounded: "{rounded.tooltip}"
    padding: "6px 13px"
  live-button:
    backgroundColor: "{colors.orange-fill-bottom-light}"
    rounded: "{rounded.capsule}"
    height: "72px"
  overlay-caption:
    textColor: "{colors.ink-text-light}"
    typography: "{typography.overlay-caption}"
    rounded: "{rounded.capsule}"
    padding: "9px 18px"
  say-card:
    textColor: "{colors.ink-text-light}"
    typography: "{typography.say-card}"
    rounded: "22px"
    padding: "24px"
  confirm-pill:
    rounded: "{rounded.pane}"
    padding: "12px 16px"
---

# Design System: Voxling

All values below come from the shipped code: `src/voxling/ui/theme.py`, `glass.py`, `motion.py`, `shell_glass.py`, `shell_live.py`, `widgets.py`, `overlay_paint.py`, `overlay_model.py`, `overlay_glass.py`, `overlay_pill.py`. The renders they were checked against are in `scratch/overlay2/` and `scratch/shell2/`. Sizes are logical (device-independent) px. Type sizes are points, because Qt sets them that way. Where the code and this file disagree, the code wins and this file is out of date.

## Overview

**Creative North Star: "A drop of living glass resting on your desktop"**

Voxling is not a window. Its face is a 56 px glass orb that rests at the bottom centre of the work area, 28 px above the taskbar on whichever display the user is on. Each surface around it (captions, the Ask panel, menus, tooltips, settings, history, setup) is made from one material: the desktop behind it is captured, blurred, made more vivid and bent at a thick lens rim. Light falls on it from the top left, with a soft caustic at the bottom. The opaque chat box and the settings dialog are deliberately not the face of the product. The user's work owns the screen, and Voxling sits on top of it.

Colour stays quiet everywhere except one place. The panes are neutral: milk-white glass in light mode, ink glass in dark, following the Windows setting. Voxling orange, the orange of the logo, is the only accent and marks the one main action, the focus ring, the caret, the current row and checked states. The orb is that orange made into light: a clear glass ball with molten orange liquid inside, and the liquid (its glowing gradient, its swirl and its bubbles) lives only there. The orb is also the only thing that moves without being asked. All other motion answers something the user did or something that changed.

Text sits directly on the glass. The glass adds its own tint until body text holds 4.5:1 over whatever is behind it, so readability is a property of the material and not of the backdrop.

**Key Characteristics:**
- One material, three thicknesses (thin, regular, thick). It is live when the screen can be captured and frosted when it cannot. Both versions have the same shape and the same light.
- Continuous-curvature squircles and capsules. There are no plain-arc corners and no square corners.
- One accent (the logo's orange). The molten liquid belongs to the orb alone.
- Glass-safe "ink" colours for all text and line icons. Opaque-surface palette colours are never used as text on glass.
- One easing curve (exponential ease-out), four meaningful durations, and the Windows "Show animations" setting is respected.
- The orb's states differ by size, shape and motion, not by colour alone. Paused, error and done also carry a painted sign.

## Colors

The palette is neutral glass with a single orange accent: the orange of the logo (`docs/assets/voxling-logo.png`, sampled `#FE4F14` to `#FE5014`). Status colours are reserved for status, and the liquid exists only inside the orb.

### Primary
- **Brand orange** (`brand-orange` `#FE5014`, `theme.BRAND`): the logo's own orange. It is a light colour (white on it is only 3.3:1), so it is used as it is only where it is a mark or a stroke, or under near-black words: the window mark (the orange V of the logo), the dark theme's accent and fill, and the ink Voxling draws on the screen.
- **Orange** (`orange-light` `#C23F0C` / `orange-dark` `#FE5014`): the accent from `theme.LIGHT`/`DARK`. It appears as the focus ring (drawn from the palette accent; 3.26:1 against the darkest light glass and 4.28:1 against the lightest dark glass), the selection wash (accent at 0.28 alpha in light, 0.42 in dark) and the countdown ring of the confirmation pill. The light accent is the brand orange deepened to burnt orange so it can carry white (5.24:1).
- **Orange fill** (`orange-fill-top-*` to `orange-fill-bottom-*`): a vertical gradient that fills the primary button, the on-state of a toggle, the drop of the live button before a conversation, and the 4 x 16 px current-page tick in the nav rail. White on the light fill measures 5.24:1 at the top stop, 6.0:1 at the middle and 6.88:1 at the bottom, and 4.70:1 or more where the resting sheen lies over the words. Near-black `#0B0F1A` on the dark fill measures 5.81 to 6.95:1 (6.07:1 or more under the sheen).
- **Allow fill** (`orange-allow-fill` `#A3340A`, `overlay_pill.ALLOW_FILL`): the confirmation pill's primary button in both themes; it deepens to `#952F08` hovered and `#882A07` pressed. Its white words hold 4.66:1 on light glass and 5.52:1 on dark at rest, under its sheen.
- **Orange ink** (`ink-accent-light` `#963210` / `ink-accent-dark` `#FF8A5C`): orange for text and line icons sitting on glass, such as links, the caret and the checked dot in a menu. They measure 4.74:1 against the darkest light glass and 6.07:1 against the lightest dark glass. The palette accent falls under 4.5:1 on light glass and is never used for text there.

### Tertiary: the liquid (orb only)
- **Liquid ember / hot / gold** (`liquid-ember` `#E4470F`, `liquid-hot` `#FF7A2E`, `liquid-gold` `#FFC27A`, `theme.LIQUID`): the resting orb. Each state's look (`theme.ORB_COLORS`) is three colours: the liquid's deep body, its hot surface and rim glow, and the bright crest, caustic and core. Hearing runs a touch hotter, thinking a deeper ember round a gold core, speaking a pale hot core; all stay within 12° of the logo's hue.
- **Liquid amber** (`liquid-amber` `#EFA514`, with `#F8C04A` and `#FFE6A8`): reconnecting and paused, 24° yellower than the resting orange. Error is red (`#D63838`, `#F26464`, `#FFB4A6`) and done green (`#1FA862`, `#34C77B`, `#A6F5CC`).
- Orange and amber are neighbours, so the orb never relies on that difference alone (see The Amber Is Not Orange Rule). The listening ring is light over the liquid on dark glass and a deep ember line on light glass; while the microphone is muted it turns a quiet grey round a struck-through microphone, and the liquid dims.
- The tray icon is the orb's silhouette in the same colours. Its listening and busy states are both orange, so they also carry the orb's marks: a ring of light (listening) and the S swirl, turning (busy). Idle is the orange dimmed toward a warm grey `#857C78`.
- The ink strokes Voxling draws on the screen (circles, arrows, highlights) are the brand orange (`ink-stroke` `#FE5014`) with a pale `#FFE1D2` core over a soft dark under-stroke, so they hold on a white page (3.30:1), on a dark app and over something orange.

### Status
- **Amber** (`state-amber` `#F5A524`, `state-amber-light` `#FFD27A`): reconnecting and paused.
- **Red** (`state-red` `#F26464`, `state-red-light` `#FF9A8A`): errors.
- **Green** (`state-green` `#34C77B`, with mint): done.
- As text on glass, these become the status inks: ok `#0B5E30`/`#3DD68A`, warn `#7A4800`/`#F5B341`, danger `#A61B1B`/`#FF8A8A` (light/dark).
- **Danger fill** (`danger-fill-*`): the Stop button's red glass. The same red in both themes; white on it measures about 5.5 to 7.4:1.

### Neutral: glass and ink
- **Milk glass** (`glass-milk`, RGB 250, 251, 255) and **ink glass** (`glass-ink`, RGB 14, 17, 24) are the tint laid over the blurred backdrop. The tint's alpha is not fixed; see Elevation & Depth.
- **Frosted base** (`frosted-base-light` RGB 206, 212, 224 / `frosted-base-dark` RGB 118, 124, 138) is the body under the tint when there is no live backdrop.
- **Body ink** (`ink-text-light` `#15171A` / `ink-text-dark` `#ECEEF2`).
- **Muted ink** (`ink-muted-light` `#4B5059` / `ink-muted-dark` `#C9CED6`, from `theme.TEXT_MUTED_ON_GLASS`) is used for secondary text, descriptions, captions and resting icons.
- **Hairlines inside glass** are light rather than grey: `rgba(20,30,60,0.10)` in light and `rgba(255,255,255,0.07)` in dark.

Measured contrast (`scratch/overlay2/contrast.txt`, live glass, worst case of white, dark, wallpaper and busy backdrops): light glass gives body 11.48:1 and muted 5.18:1. Dark glass gives body 6.73:1 and muted 4.95:1. Frosted glass gives light 16.74 / 7.56 and dark 8.53 / 6.27. Every ink against the worst-case glass luma reaches 4.68:1 or better.

### Named Rules
**The One Orange Rule.** The logo's orange is the only accent. Per surface it marks the single main action, plus focus, selection and the current choice. A second accent hue does not exist.

**The Liquid Stays Home Rule.** The molten liquid moves only inside the orb: its glowing ember-to-gold gradient, its fold and crest, its swirl and its bubbles. Elsewhere the orange is a flat accent under The One Orange Rule. No pane, button, background or drawn ink borrows the liquid.

**The Amber Is Not Orange Rule.** The resting orb is orange and "wait" is amber, and at a glance those are neighbours. So every waiting or failing state carries a shape as well as its colour: paused shows pause bars and its liquid lies flat and still, reconnecting's arc is broken in the middle, error shakes once and shows "!", and all three put a word beside the orb. A still frame with every state repainted in one colour must still tell each pair apart (`test_every_pair_of_states_differs_in_a_still_without_colour`).

**The Ink Rule.** Text and line icons on glass use `ink()` tones, never the palette's `text_muted`, `accent` or status hexes. Those palette colours were tuned for opaque surfaces and drop to about 3.3:1 on thin glass.

## Typography

**Body Font:** Segoe UI Variable Text (falls back to Segoe UI Variable, Segoe UI, Arial)
**Mono Font:** Cascadia Mono (falls back to Consolas, Courier New)

**Character:** This is the Windows system voice and is used without ornament. Hierarchy comes from size and a single weight step (400 to 600). Hinting is set to `PreferNoHinting` so the variable face renders smoothly on glass.

### Hierarchy
- **Display** (600, 21pt): the one large line on a setup step.
- **Title** (600, 16pt): a window's page title, for example "General" in settings.
- **Heading** (600, 12pt) and **Lead** (400, 12pt, muted ink): a section heading, and the explanatory line under a title.
- **Section** (600, 11.5pt): group names above a card, for example "Appearance" or "On your PC".
- **Body** (400, 10.5pt): the default for every widget, menu row, button and field. **Strong** (600, 10.5pt) is used for setting titles, the primary and Stop buttons and the current nav row.
- **Caption** (400, 9.5pt, muted ink): footnotes, hints and tooltips. **Mono** (9.5pt, muted) is for keys and identifiers.
- **Overlay**: captions 11pt/500, the label beside the orb 9.5pt/500, the user's own words 9.5pt/400, the say card 12pt/400.
- **Keycaps**: 9.5pt/600 on a 26 px cap.

### Named Rules
**The One Step Rule.** Only two weights are used, 400 and 600, with 500 reserved for text floating over the desktop (overlay captions and labels). Emphasis comes from weight or size and never from colour, case or tracking.

**The Reading Side Rule.** Overlay text is laid out leading-side. It mirrors for right-to-left text based on the first strong character, and it wraps at word boundaries.

## Layout

A window is a pane of glass inside a transparent margin of `shadow_margin()` = 44 px (blur 30 + drop 12 + 2), which leaves room for the shadow. The top 56 px of the pane works as a drag handle. Resizable windows resize from a 6 px band at the pane edge. Caption buttons (minimise, close) are 34 px ghost discs at the top right.

The spacing scale is `theme.SP` = 0, 4, 8, 12, 16, 20, 24, 32, 40. Layouts actually use 18 px pane insets (Ask panel 18/14/12/16 and 18/12/14/14), 24 to 26 px window headers, 40 to 48 px setup margins, 10 to 14 px vertical spacing between groups, and 24 px between a setting's words and its control. Settings are a left nav rail of 42 px rows inside a card well, with content on the right in cards of setting rows separated by hairlines.

Every control's widget is 40 px tall: a 34 px body plus 3 px on each side (`FOCUS_PAD`) reserved for the focus ring, so focus never shifts the layout.

The overlay keeps the orb at the bottom centre of the work area (`HOME_GAP` 28 px). Captions stack 14 px apart with a maximum width of 560 px. The label beside the orb sits 12 px from it, with a maximum width of 300 px. The say card is at most 440 px wide and 9 lines. Groups of rows appear in a stagger of 30 ms per row, capped at 150 ms.

## Elevation & Depth

Depth comes from the material and not from layered opaque cards. Each surface is glass: blur, a vivid boost, a tint that adapts to the backdrop, a lens rim that magnifies what is behind it, a top sheen, a bottom caustic and a specular edge. A single soft shadow sits under each floating pane.

### The three levels (`glass.LEVELS`)

| Level | Used for | Blur | Vivid | Tint min to max | Rim width | Rim zoom | Frosted opacity |
|---|---|---|---|---|---|---|---|
| **thin** | orb, captions, label, tooltip | 16 | 1.55 | 0.26 to 0.66 | 7 | 1.14 | 0.86 |
| **regular** | Ask panel, menus, say card, confirm pill | 26 | 1.45 | 0.46 to 0.80 | 9 | 1.10 | 0.94 |
| **thick** | settings, history, setup | 34 | 1.30 | 0.80 to 0.92 | 10 | 1.06 | 0.98 |

- **Adaptive tint.** The glass measures the 10th and 90th percentile luma of the blurred backdrop. It tints just enough for the finished surface to reach luma 0.80 (light) or 0.17 (dark), clamped to the level's range. Glass that carries text in the overlay may tint up to 0.84.
- **Lens rim.** Inside a ring as wide as the level's rim, the backdrop is drawn sharper (blur x0.22, vivid x1.08) at 0.78 opacity and magnified about the centre by the rim zoom. This reads as refraction.
- **Light.** The top sheen runs white alpha 96 (light) / 30 (dark) to 0 over the top 150 px. The bottom caustic is a radial white at 60 / 22. The specular edge is a 1.2 px inner gradient line, brightest at the top left (alpha 235 / 150), down to 50 / 14 at 70%, back up to 150 / 60 at the bottom right. Outside that is a 1 px hairline of black at 34 / 70.
- **Live or frosted.** `Backdrop` captures the screen under the pane at up to 12 fps and re-renders only when the backdrop changes. This is possible because Voxling's windows are excluded from capture. Without capture, or with "See-through glass" turned off, the same pane is frosted: the frosted base under the tint at the level's frosted opacity, with the same shape and light.
- **Glass on glass** (`paint_inner`): a control or card inside a pane has no second backdrop. It is drawn as light: a white fill at alpha 96 (light) / 22 (dark) multiplied by `strength`, a top sheen, and a 1 px specular edge. Light glass adds a faint `rgba(20,30,60,0.09)` outer line to hold its edge. `strength` runs from about 0.45 (rail well) through 0.75 (resting button) to 1.6 (current nav row, hover and press).

### Shadow Vocabulary
- **Pane shadow** (`glass.paint_shadow`): the pane's squircle, dropped 12 px, blurred 30 px, tinted RGB 6, 10, 22, at strength 0.26 (light) / 0.46 (dark). Every floating pane and window has one.
- **Overlay text glass shadow**: the same idea, smaller (say card: blur 18, drop 7).
- **Orb shadow**: two radial pools of RGB 6, 10, 26. An ambient one sits 0.34r + 3 px below the centre (alpha 0.20 light / 0.34 dark). A tight contact one sits at 0.78r (0.18 / 0.30). On top of them is the liquid's reflection: a flat pool of the hot colour at 0.98r (0.14 light / 0.26 dark, times the energy). All three soften by 45% when the orb becomes a ring.
- **Toggle bead**: a 1.2 px contact shadow, `rgba(0,10,40,0.24)`.

### Named Rules
**The One Material Rule.** Every surface is `glass`, at one of three levels. Nothing is an opaque card on an opaque window.

**The Readability-Is-the-Glass Rule.** Contrast is guaranteed by the tint adapting to the backdrop, not by choosing darker text per screen. When adding a surface, pick the level; do not hand-tune its alpha.

**The Frosted Twin Rule.** Every glass surface must look finished without a backdrop. The frosted version is the same object, not a degraded one.

## Shapes

- **Squircles everywhere.** `glass.squircle` makes corners whose curvature eases in and out (the corner starts 1.28r along the side, with control distance 0.36 of that). The rim highlight follows the outline, so a plain-arc join would show.
- **Radii** (`theme.R_*`): control 14, card 20, window 22, pane 28, orb 28. Menu rows are 12, tooltips 14, the say card 22 (card + 2). The inline notice is card − 4 = 16 and radio cards are card − 2 = 18.
- **Capsules.** Buttons, toggles, segmented controls, nav rows, the live button, overlay captions and labels all use half their height as the radius. Overlay captions switch from capsule to 22 px continuous corners once they wrap onto more than one line.
- **The drop.** The orb is a circle at rest, a rippling circle while hearing, a capsule stretched along its direction of travel in flight, and a ring (50 px outside, 26 px hole) when it sits on a target.
- **Line icons** are painted paths (`paint_glyph`), 1.5 to 1.6 px stroke, 14 to 16 px box, in ink colours. The app does not use font glyphs or emoji as icons.

## Components

Controls are glass on glass. Hover, press and focus are eased values from 0 to 1 (`Fx`), not instant switches. Press scales the body to 0.97 over 110 ms. Focus is an orange ring that follows the squircle: a 4 px glow at 0.20 alpha and a 1.6 px line at 0.95. It appears only when focus arrived from the keyboard, except on text fields, which show it on any focus. An error rings the control in danger ink instead.

### Buttons
- **Shape:** capsule, 34 px body inside a 40 px widget, 18 px horizontal padding, 10.5pt.
- **Primary:** the orange fill with a top sheen and a specular edge, 600 weight. White ink in light, `#0B0F1A` in dark. Hover lifts it 6% lighter and press lifts it 9%. Disabled is 0.45 opacity. There is one per surface.
- **Secondary:** glass on glass at strength 0.75, rising by 0.45 on hover and 0.5 on press, with an extra sheen on press. Body ink, 400 weight.
- **Stop:** red glass (danger fill), white 600 text. Used only to stop Voxling.
- **Ghost:** nothing until hovered, then glass on glass. Muted ink turns to body ink on hover. Caption buttons are ghost discs, and the close glyph turns danger red on hover.
- **Link:** accent ink, underlined on hover.
- **Busy:** a 14 px spinner beside the label, and clicks are held.

### The Ask panel on a low screen

The panel grows with its content. When the screen has less room, the middle (captions, receipt, notices, task card) scrolls as one part, with a hairline at the edge where it goes on and the glass scroll bar in the pane's margin. The header, the live button with End, Stop or Undo, and the request box never scroll. Tips and examples fold away first. The newest step while a job runs, and the result after it, is in view until the user scrolls. Never add a second scroll bar inside the middle.

### The live button (signature, Ask panel)
A 72 px capsule that sums up the conversation in one line. When off, it is glass with a microphone and the words "Start talking". When on, the capsule fills with orange over 200 ms, the drop on its left shows a stop mark, a 7-bar meter on the right follows the voice, and the elapsed time sits beside it. Its words are listed under Copy below.

### Inputs / Fields
- **Style:** a glass well (`kind="field"`, strength 0.85, +0.25 on hover), 14 px radius, 34 px body. The text caret is a 1.8 px orange bar drawn by Voxling.
- **Focus:** an orange ring on any focus. **Error:** a danger ring. **Disabled:** strength x0.6 and text at 0.45 alpha.
- **Choice (combo):** the same well with a chevron. Its popup is a regular-glass `GlassMenu`.

### Toggles, segments, ticks, sliders
- **Toggle:** a 54 x 36 widget with a 28 px capsule track of glass that fills with orange as it turns on. The thumb is a white glass bead (22 px) that slides over 200 ms and stretches 6 px while pressed.
- **Segmented:** a glass capsule track in which the current option is a raised glass capsule with 600 text.
- **Tick (checkbox):** a glass square that fills with orange and shows a white check.
- **Slider:** an orange-filled track and a white glass bead.

### Cards / Containers
- **Corner Style:** 20 px squircle (`R_CARD`).
- **Background:** glass on glass (`GlassCard`, `paint_inner`). There is no border beyond the specular edge.
- **Internal Padding:** 18 px with 12 px spacing (`card()`). Setting rows are separated by light hairlines.

### Navigation
- **Nav rail:** a glass well of 42 px rows. The current row is a raised glass capsule (strength 1.6) that slides to the new row over 200 ms, with a 4 x 16 orange tick and 600 text. Hovered rows show a faint capsule and switch to body ink. Arrow keys, Home and End move the selection.
- **Menus** (`GlassMenu`, tray and combo popups): regular glass at 20 px radius with 6 px padding. Rows are 12 px capsules. The active row is glass on glass at strength 1.25, and a checked row carries a 3.6 px orange dot. Separators are hairlines inset 16 px. The menu fades in over 200 ms. A menu too tall for its place stays one column of whole rows and scrolls: the glass scroll bar lies in 8 px the rows give up at their trailing end, a hairline marks the edge where the list goes on, and the current choice is in view as it opens. It opens above its control when there is more room there.
- **Tooltips** (`GlassTip`): thin glass, 14 px radius, 9.5pt, at most 300 px wide. They appear 20 px below the pointer and stay on screen for at least 3.5 s, or 60 ms per character if longer.
- **Scroll bars:** a 4 px ink capsule (0.30 alpha) that widens to 6.5 px (0.52) when hovered. It appears on hover or scroll and fades 1.1 s after the last movement.
- **Page changes** (`FadeStack`): the new page cross-fades in over 380 ms while sliding up 12 px. When going back, the slide runs the other way.

### Windows and panes
- **Arrival:** the pane grows from 0.94 to 1 while its opacity rises, over 380 ms on the one curve. It grows from the pane's centre, or from an anchor; the Ask panel grows out of the orb. **Leaving:** it reverses in 253 ms (two thirds of the arrival). Esc dismisses.
- **Levels:** Ask panel is regular at R_PANE 28. Settings, history and setup are thick at R_WINDOW 22.

### The orb (signature)
The orb is a clear glass ball with molten orange liquid inside. Its layers, from the bottom: the orb shadow and the liquid's warm reflection, an optional bloom (a faint warm light, never a halo), thin glass (with the tint scaled to 0.5 in light and 0.32 in dark, so what is behind shows through the top of the ball), and the liquid. The liquid is a warm wash through the glass (strongest low down), then the liquid itself: it rests a little below the middle and climbs to the right through a gentle S, filled from a gold surface through the hot orange to the ember body and back to hot at the bottom, with a hot heart low inside it (added with screen blending on dark glass). A translucent fold rides the surface with a bright crest line along its top. Five bubbles (small rings of light with a specular point) rise slowly and fade in and out. Above the liquid come a volume shade toward the bottom right, a gold caustic at the bottom, the rim lit by the liquid (brightest at the edge), the state's mark, a specular glint rotated −28° at the top left with a bright spark, the specular rim, and a 1 px warm inner line.

The liquid's waves travel with *spin*, and the voice makes them surge (hearing). *Slosh* is how high they wave: 0 lies flat and still. Thinking draws the liquid into an S swirl that turns. Each state blends into the next over `DUR_ORB` 520 ms on the one curve. Sizes are diameters. *Energy* is the liquid's brightness, and *spin* is in turns per second.

| State | Size | Shape and motion | Liquid (deep, hot, bright) | Energy |
|---|---|---|---|---|
| **idle** | 40 | a small still bead, the liquid still (slosh 0.7), no mark, no frames | ember, hot, gold | 0.26 |
| **connecting** | 56 | a bright arc running round a third of the rim (0.75 turns/s), the liquid stirring with it, bloom 0.05 | ember, hot, gold | 0.80 |
| **listening** | 56 | a thin ring of light just inside the rim, a slow 4 s breath (±2.5%), the liquid rocking gently (0.08) | ember, hot, gold | 0.80 |
| **hearing** (user speaking) | 56 | the ring as a travelling wave; the rim ripples with the microphone (0.08 of radius per unit level, 3/5/2-lobe waves), swells up to +12%, and the liquid moves faster (0.24, slosh 1.15) and surges higher with the voice | `#F04A10`, `#FF8A3D`, `#FFD08A` | 0.84 |
| **thinking** | 56 | the liquid drawn into an S swirl turning round a gold core (0.28 turns/s), three points of light circling | `#C2360A`, `#FF6A22`, `#FFB45C` | 0.86 |
| **speaking** | 56 | a hot white core; the inner light rises and falls with Voxling's voice (glow 0.95, swell +6%) | `#E4470F`, `#FF8A3D`, `#FFE0B0` | 0.74 |
| **acting** | 46 | a hole at the centre with a light running round it (70°, 2.6x the liquid's speed); flies to the target in 420 ms, stretching up to 1.5x along its path, then opens into a 50/26 px ring around the target, the light running round the ring, with the target's label beside it | `#E4470F`, `#FF7A2E`, `#FFE1D2` | 0.86 |
| **reconnecting** | 50 | the connecting arc broken in the middle (a 30° gap), a slow pulse (2.4 s, ±0.24 energy, ±2% size), low waves (0.6) | amber | 0.62 |
| **error** | 50 | one short shake (360 ms, 5 px, decaying), a painted "!" sign, low waves (0.45) | red | 0.86 |
| **paused** | 52 | still, painted pause bars, the liquid lying flat (slosh 0) | amber | 0.84 |
| **done** | 56 | green liquid with a check that draws itself in (300 ms), lingering for 1.5 s before fading back | green | 0.92 |

Signs are pressed into the glass so that state never relies on colour alone. In light mode the sign is a deep shade (0.42) of the state colour with a light edge 0.8 px below. In dark mode it is white over a dark edge. Only error, paused and reconnecting show a word label beside the orb; the other states speak through shape. Microphone level is smoothed with a 28 ms attack and 220 ms release, the speaker with 35 / 180 ms.

The orb is vector paint: nothing is blurred per frame, and each bubble is a small sprite drawn once per size and colour (`_bubble_sprite`). Measured with `demo_overlay --measure` (2560 x 1440 at 125 %, live glass): a hearing frame paints in about 2.5 ms (2.0 ms with the old aurora), and a resting orb paints nothing.

### Overlay text
- **Captions:** thin glass capsules, padding 18/9 (Voxling) and 14/6 (the user), growing word by word. A finished line lingers for 2.5 s and fades over 260 ms.
- **Say card:** regular glass at a 22 px radius, with the text in an inset glass well (12 px + 12 px), for things the user must read, such as a code or an address.
- **Confirm pill:** regular glass at R_PANE, padding 16/12, 34 px buttons ("Not now", and "Allow" or "Use my mouse"), and a 26 px countdown ring. It never takes keyboard focus away from the user's app.
- **Ink:** strokes 3 px brand orange over an 11 px and a 7 px soft dark under-stroke, with a 1.1 px `#FFE1D2` core. They draw on over 260 ms and fade over 260 ms. Highlights are an orange squircle (radius ≤ 10) filled at 0.14.

### Motion
- **Curve:** `EASE_OUT` cubic-bezier(0.16, 1, 0.3, 1). Frame-by-frame code uses the matching exponential `1 − 2^(−10t)`. There is one curve and no bounce.
- **Durations:** press 110 ms (`DUR_PRESS`), routine state change 200 ms (`DUR_STATE`: hover, focus, toggles, menus, caption fade-in), pane arrival 380 ms (`DUR_PANE`, leaving in 253 ms), orb state change 520 ms (`DUR_ORB`). The overlay also uses older constants: 120 ms (label detach), 180 ms (label attach), 260 ms (caption, ink and say-card fades, orb disappearing) and 420 ms (orb flight).
- **What moves and why:** a control acknowledges a press, a pane arrives or leaves, a page changes, and the orb shows what Voxling is doing. Only the orb moves on its own, and only in states that mean something (the liquid rocking, listening breath, hearing ripple and surge, thinking swirl, speaking light, acting's running light, reconnecting pulse). Idle, error after its shake, and paused are still.
- **Reduced motion:** `motion.enabled()` follows Windows' "Show animations" (`SPI_GETCLIENTAREAANIMATION`) unless the user forces it on or off in Settings > General > Animation. When motion is off, every duration is 0 and changes land in one step. The orb jumps straight to its state's look, its liquid and bubbles hold still, it does not spin, ripple, breathe or shake, and shows voice level as brightness (quantised to 16 steps) instead of a ripple. Flights become jumps, signs are drawn in full, and spinners stop.

## Copy

- Plain words a non-technical Windows user would say. Never say model, API, token, endpoint or latency in anything a user reads.
- Each state gets one short line, in sentence case, without exclamation marks. The live button's lines are "Start talking", "Starting", "Listening" ("Muted" while the microphone is muted), "You're speaking", "Thinking", "Speaking", "Working: {what}", "Reconnecting" and "The conversation could not start. Click to try again."
- Warnings are calm and specific, for example "Ending in {n} s unless you speak".
- Buttons are short verbs or answers: "Allow", "Not now", "Use my mouse", "Stop", "Replace".
- Setting descriptions say what will happen to the user, not what the setting is: "Your desktop shows softly through Voxling's windows. Turn it off on a slow PC; the glass turns frosted."
- Tooltips name the action and its key: "Close (Esc)".

## Do's and Don'ts

### Do:
- **Do** build every new surface from `glass.paint_glass` / `paint_pane` at thin, regular or thick, with its `shadow_margin()` (44 px) of room.
- **Do** draw text and line icons with `ink()` tones (body `#15171A`/`#ECEEF2`, muted `#4B5059`/`#C9CED6`). Check new inks against glass luma 0.80 (light) and 0.17 (dark) for 4.5:1.
- **Do** use `glass.squircle` for every rounded shape, and half the height for capsules.
- **Do** use `paint_control` kinds (primary, secondary, danger, ghost, field) and `paint_focus_ring` for every control, inside a 40 px widget with a 34 px body.
- **Do** animate with `motion.Animator` / `shell_glass.Animator` on `EASE_OUT`, using `DUR_PRESS` 110, `DUR_STATE` 200, `DUR_PANE` 380 or `DUR_ORB` 520, so that motion-off works automatically.
- **Do** give every orb state a difference in shape or motion, and a painted sign where colour would otherwise carry the meaning.

### Don't:
- **Don't** paint the molten liquid (its ember-to-gold gradient, swirl or bubbles) anywhere but inside the orb.
- **Don't** use `theme.LIGHT/DARK.text_muted`, `accent` or status hexes as text on glass. They fall to about 3.3:1.
- **Don't** add a second accent hue, or use the orange for anything other than the main action, focus, selection and current state.
- **Don't** draw opaque cards or windows. The opaque `theme.stylesheet()` with its 6/10/14 px radii is a leftover from before the glass, not a pattern.
- **Don't** make anything other than the orb move on its own, and don't add decorative loops.
- **Don't** use plain-arc rounded rectangles for surfaces whose rim highlight follows the outline.
