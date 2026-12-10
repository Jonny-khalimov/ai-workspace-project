import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** Label + required input, used by the login and sign-up forms. `hint` shows below the input. */
export function Field({
  id,
  label,
  hint,
  ...inputProps
}: { id: string; label: string; hint?: string } & React.ComponentProps<"input">) {
  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor={id}>{label}</Label>
      <Input id={id} name={id} required aria-describedby={hint ? `${id}-hint` : undefined} {...inputProps} />
      {hint && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

/** Same rule as Supabase Auth (supabase/config.jsonc): 8+ characters, letters and digits. */
export const PASSWORD_PATTERN = "(?=.*[A-Za-z])(?=.*\\d).{8,}";
