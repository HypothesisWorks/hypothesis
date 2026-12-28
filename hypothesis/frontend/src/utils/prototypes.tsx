import { compareKeys } from "src/utils/utils"

declare global {
  interface Array<T> {
    /**
     * Similar to Array.sort, but uses a per-item key function, like python's list.sort(key=lambda x: x.id).
     */
    sortKey<K extends any[] | string | number>(key: (item: T) => K): T[]
  }
}

if (!Array.prototype.sortKey) {
  Array.prototype.sortKey = function <T, K extends any[] | string | number>(
    key: (item: T) => K,
  ): T[] {
    return this.sort((a, b) => compareKeys(key(a), key(b)))
  }
}
