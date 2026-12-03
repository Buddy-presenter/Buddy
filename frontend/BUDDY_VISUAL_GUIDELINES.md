# Buddy visual guidelines

For every change to the desktop UI, read this guide and the [Apple Design skill](skills/apple-design/SKILL.md) first. Treat the skill's interaction principles as guidance for PySide6: translate the ideas to native Qt behavior instead of copying web-only CSS or JavaScript examples.

## Color palette

Buddy uses two colors: black and Buddy orange. Every surface is a shade of black, text is
white or gray, and orange is the only accent. There are no blues, greens, reds or other hues
in the app, the hosted sign-in pages (`infra/terraform/modules/environment/branding/`) or the
browser return page. Presentation slide contents keep their original colors.

The tokens live in [theme.qss](src/buddy_desktop/theme.qss); painted widgets use the same values.

| Token | Hex | Use |
| --- | --- | --- |
| Black | `#000000` | App canvas and page background. |
| Surface | `#0C0C0C` | Cards, the slide stage and the sidebar. |
| Raised | `#141414` | Inputs, secondary buttons and the selected navigation row. |
| Hover | `#1C1C1C` | Hover on raised controls. |
| Line | `#1E1E1E` | Card borders and dividers. |
| Strong line | `#2C2C2C` | Control borders. |
| Text | `#F4F4F4` | Headings and primary text. |
| Secondary text | `#A3A3A3` | Supporting copy, captions and in-progress statuses. |
| Muted text | `#5E5E5E` | Table headers and disabled text. |
| Orange | `#F5843D` | The one accent: primary actions, the current step, focus, Ready. |
| Orange hover | `#FF9852` | Hover on orange controls. |
| Orange pressed | `#DE6F2B` | Pressed orange controls and the progress gradient start. |
| Ember | `#1F1107` | Selected rows and quiet orange-tinted panels. |
| Ember line | `#6B3714` | Borders of ember panels and disabled orange controls. |
| On orange | `#140800` | Text and icons on orange. |

## Applying the palette

- One orange element leads each screen: the primary action of the path (Upload, Present) or
  the listening orb. Secondary actions are raised black buttons; tertiary ones are quiet text.
- Show the path as it is: upload, review, then present. The header's steps and the Home
  cards follow that order; number steps only where they really are a sequence.
- Status uses wording first and color second: Ready is orange; work in progress is gray.
- Corner radii: 8 px for controls, 14 px for cards and the slide stage, full for pills.
- Keep motion quiet and meaningful (the orb breathes while listening and flares when Buddy
  acts) and honor reduced motion.
