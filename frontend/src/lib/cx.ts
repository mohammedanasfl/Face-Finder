/** Join class names, skipping empty ones: cx("a", isOn && "b") -> "a b" or "a". */
export function cx(...classes: (string | false | null | undefined)[]) {
  return classes.filter(Boolean).join(" ");
}
