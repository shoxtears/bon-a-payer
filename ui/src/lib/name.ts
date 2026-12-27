import "server-only";
import { cookies } from "next/headers";

export const NAME_COOKIE = "bap_name";

/** The name a person gave. There is no login: it is only a name for the audit trail. */
export async function myName(): Promise<string> {
  return (await cookies()).get(NAME_COOKIE)?.value ?? "";
}
