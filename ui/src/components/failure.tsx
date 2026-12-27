import Link from "next/link";

/** ``status`` 0 means that the API did not answer at all. */
export function Failure({ status, detail }: { status: number; detail: string }) {
  return (
    <div className="failure" role="alert">
      <h1>{status === 0 ? "The API is not reachable" : "The API could not answer"}</h1>
      <p>{detail}</p>
      <p>Nothing on this page was changed. Load it again when the system is back.</p>
      <p>
        <Link href="?" prefetch={false}>
          Try again
        </Link>
      </p>
    </div>
  );
}
