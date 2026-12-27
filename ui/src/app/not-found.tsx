import Link from "next/link";

export default function NotFound() {
  return (
    <div className="failure">
      <h1>No such page</h1>
      <p>
        <Link href="/">Open the queue</Link>
      </p>
    </div>
  );
}
