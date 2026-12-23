// Class lists the reading view and the side-by-side rows share.

// Long chapters: the browser skips layout and paint of rows off screen (no virtualisation
// library needed, §5.4); 120px is the size it assumes for a row it has not laid out yet.
export const LAZY_ROW = '[content-visibility:auto] [contain-intrinsic-size:auto_120px]'

// The translation box: frame and fill come per state (two border colours in one class list
// would leave the winner to stylesheet order), the rest is the shared input look.
export const EDIT_BOX =
  'text-reading-vi w-full resize-y rounded-[10px] border p-3 text-ink placeholder:text-ink-muted/70 transition-colors duration-150 focus:outline-none focus-visible:outline-2 focus-visible:outline-focus'
