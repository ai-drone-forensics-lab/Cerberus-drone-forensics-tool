# Intake assets

- `drone-field-left.png`: existing ImageGen background from the local CERBERUS
  web preview, copied unchanged.
- `cerberus-mark.png`: embedded PNG extracted from the user-supplied `Vector.svg`;
  XAML applies the existing brown tint through an opacity mask.
- `Fonts/KimjungchulMyungjo-*.otf`: original Junglim Kim jung chul Myungjo files.
  [Official distribution](http://font.junglim.com/). The supplied license is
  included as `Fonts/Kimjungchul-license.pdf`.
- `Fonts/HeirofLightOTF*.otf`: original Heir of Light OTF files from the existing
  preview. [Official distribution](https://heiroflighteclipse.com2us.com/ko?r=p6),
  [usage information](https://heiroflight.gamevil.com/).

No font outlines or font names have been modified. Source files were copied
from the parent workspace's `.local/web-ui-preview/assets`.

## Dashboard

- `dashboard-flight.png` is a lossless PNG conversion of the existing
  `drone-field.webp` for WPF image decoding. It is not a replacement design.
- `Maps/gallery.css`, `Maps/gallery.js` and `Maps/cards.json` derive from the
  local preview's gallery CSS/JavaScript and synthetic sample routes, with
  adaptations for an isolated gallery and detail dialog. None are evidence.
- `Maps/neutral-map-style.json` and `Maps/vendor` are copied from that same
  preview. MapLibre's license is included as `Maps/vendor/LICENSE.txt`.
- `Themes/Icons.xaml` converts the existing SVG primitives into WPF drawings.

## Workspace pages

- `Fixtures/case.json` contains the original web sample records, excerpts,
  timeline grouping and relationship graph coordinates. It is synthetic UI
  material, not parsed local evidence.
- `Fixtures/demo-db` contains unchanged copies of the existing sample databases.
- `Flight` contains separately packaged copies of the existing flight map,
  navigation renderer, analysis fixture and styles, plus a desktop-host adapter.
  The adapter forwards validated original-file and timeline links to WPF.
  Original web source files and local preview services are not modified.
