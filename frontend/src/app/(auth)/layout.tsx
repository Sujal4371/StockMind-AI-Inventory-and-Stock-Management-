export default function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="twill flex min-h-dvh flex-col">
      <div className="flex flex-1 items-center justify-center px-4 py-10">
        <div className="w-full max-w-[26rem]">
          <p className="mb-6 flex items-center gap-2.5 text-white">
            <span aria-hidden className="grid size-8 place-items-center rounded-md bg-white/12 text-sm font-semibold">
              SM
            </span>
            <span className="text-lg font-semibold">StockMind</span>
          </p>
          <div className="relative overflow-hidden rounded-lg bg-surface shadow-2xl">
            <div aria-hidden className="selvedge-x absolute inset-x-0 top-0 h-1" />
            <div className="px-6 pb-6 pt-7 sm:px-8">{children}</div>
          </div>
          <p className="mt-6 text-sm text-indigo-ink/80">
            Stock, purchasing and production planning for textile manufacturers.
          </p>
        </div>
      </div>
    </div>
  );
}
