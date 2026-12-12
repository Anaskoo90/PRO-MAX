import styles from "./Pagination.module.css";
import { T, tr } from "../i18n/I18n";

interface PaginationProps {
  page: number;
  totalPages: number;
  total: number;
  onPageChange: (page: number) => void;
}

export function Pagination({ page, totalPages, total, onPageChange }: PaginationProps) {
  return (
    <div className={styles.pagination}>
      <button disabled={page <= 1} onClick={() => onPageChange(page - 1)}>
        <T>Previous</T>
      </button>
      <span className={styles.summary}>
        {tr("Page")} {page} {tr("of")} {Math.max(totalPages, 1)} · {total} {tr("total")}
      </span>
      <button disabled={page >= totalPages} onClick={() => onPageChange(page + 1)}>
        <T>Next</T>
      </button>
    </div>
  );
}
