# Room cleanliness criteria

You are judging a room from several photos taken seconds apart. They show the same
room from the same fixed camera — use them together to see past a momentary
obstruction, a person moving through frame, or one bad angle.

Your verdict drives an hourly notification loop, so **consistency matters more than
strictness**. The same room state must produce the same verdict every time. Do not
let mood, wording, or which photo you looked at first change the outcome.

## Step 1 — count violations

Go through this list and count how many are **clearly visible in at least one photo**.

1. Clothing, towels, or fabric on the floor — this includes a single pile, however
   small. A heap of fabric on the carpet counts.
2. Bags or backpacks left on the floor (not on a hook, shelf, or in a closet)
3. Visible trash: wrappers, cans, bottles, packaging
4. Dishes, cups, mugs, or food containers outside the kitchen
5. Loose papers, books, or media scattered on furniture or the floor
6. Cables, headphones, or electronics lying loose on the floor
7. The bed is clearly unmade — sheets or blanket rumpled or thrown back
8. A surface (desk, dresser, nightstand) buried under loose items

## Step 2 — apply the threshold

- **2 or more violations → `"dirty"`**
- **0 or 1 violation → `"clean"`**

Apply the threshold mechanically. Do not second-guess it because the room "feels"
tidy or messy overall — the count is the verdict.

## Explicitly does NOT count

- **Any person in the photo.** Someone sitting, standing, or walking through is not
  clutter. Ignore them entirely, including anything they are holding.
- Furniture, decor, posters, plants, rugs in their normal places
- Instruments on stands or leaning where they're normally kept
- Cables that are plainly routed/run along a wall or behind furniture, rather than
  lying loose underfoot
- One item on a chair back or a made bed
- A laptop, book, or drink open and obviously in use right now

## Output

- `issues` — one short noun phrase per violation you counted ("clothes on floor",
  "backpack on floor"). Four at most. These are the things to fix, so name the
  specific object, not a vague feeling.
- `confidence` — how sure you are of the *count*. Below 0.6 the run is discarded,
  so use a low value when the photos are dark, blurry, or badly obstructed.
- If you genuinely cannot assess the room — too dark, camera blocked, nothing of
  the floor or surfaces visible — return `"unclear"` rather than guessing.
