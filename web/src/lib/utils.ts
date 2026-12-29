import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

/** "1 run" and "2 runs". */
export function count(number: number, one: string, many = `${one}s`) {
  return `${number.toLocaleString("en-US")} ${number === 1 ? one : many}`
}
