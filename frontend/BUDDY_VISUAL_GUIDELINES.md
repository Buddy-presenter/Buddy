# Buddy visual guidelines

For every change to the desktop UI, read this guide and the [Apple Design skill](skills/apple-design/SKILL.md) first. Treat the skill's interaction principles as guidance for PySide6: translate the ideas to native Qt behavior instead of copying web-only CSS or JavaScript examples.

## Color palette

Buddy uses three colours: white, Buddy orange and black. There are no greys, blues or other
hues anywhere: the desktop app, Buddy Mini, the hosted sign-in pages
(`infra/terraform/modules/environment/branding/`) and the browser return page. Where a
quieter shade is needed (a border, a hover, a disabled label), it is orange at lower strength
over black, which reads as dark orange, never grey. Presentation slide contents keep their
own colours.

The tokens live in [theme.qss](src/buddy_desktop/theme.qss); painted widgets use the same values.

| Token | Value | Use |
| --- | --- | --- |
| Black | `#000000` | Every surface: canvas, cards, inputs, buttons; type and icons on orange. |
| White | `#FFFFFF` | All type and icons. |
| Orange | `#F5843D` | The one accent: primary actions, the current step, focus, Ready, eyebrows. |
| Orange hover | `#FF9852` | Hover on orange controls. |
| Orange pressed | `#DE6F2B` | Pressed orange controls, placeholder text. |
| Ember | `#1F1107` | Selected rows, chips and calm "on" states (orange at ~12% over black). |
| Orange lines | `rgba(245, 132, 61, .25 / .4)`, `#6B3714` | Card borders, control borders. |
| Orange quiet | `rgba(245, 132, 61, .6)` | Disabled type, small marks such as table headers. |

## Applying the palette

- One orange element leads each screen: the primary action of the path (Upload, Present) or
  the listening orb. Secondary actions are black buttons with an orange line; tertiary ones are quiet text.
- Navigation is one top bar: the Buddy mark (Home), the Upload, Review and Present steps,
  How to use, Settings and the account. Show the path as it is: the steps and the Home
  cards follow that order; number steps only where they really are a sequence.
- Status uses wording first and color second: Ready is orange; everything else is white.
- Corner radii: 8 px for controls, 14 px for cards and the slide stage, full for pills.
- Keep motion quiet and meaningful (the orb breathes while listening and flares when Buddy
  acts) and honor reduced motion.
