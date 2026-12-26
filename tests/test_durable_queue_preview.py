import sqlite3
import tempfile
import unittest
from pathlib import Path

from plainc.durable_queue_preview import LeaseLost, Queue, QueueError, canonical, payload


class DurableQueueTransitionTests(unittest.TestCase):
    def test_expired_generation_cannot_write_and_receipt_ack_is_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"private"
            document=canonical({"recipient":"Alfa","amount":1250,"total":1275})
            with Queue(root,initialize=True) as first, Queue(root) as next_worker:
                job=first.enqueue("invoice","billing-1",payload('{"recipient":"Alfa","amount_cents":1250}'),3,1000)
                stale=first.claim(100,1000)
                resumed=next_worker.claim(100,1100)
                self.assertEqual(resumed["id"],job["id"])
                self.assertGreater(resumed["generation"],stale["generation"])
                with self.assertRaises(LeaseLost):
                    first.finish(stale,document,None,0,1101)
                self.assertEqual(next_worker.invoices(),[])
                # Actual SQLite failure after the insert rolls back both the
                # proposed receipt and acknowledgment, not just the latter.
                next_worker.db.execute("""CREATE TRIGGER test_abort_finish BEFORE UPDATE ON jobs
                    WHEN NEW.state='done' BEGIN SELECT RAISE(ABORT,'test-ack'); END""")
                with self.assertRaisesRegex(sqlite3.IntegrityError,"test-ack"):
                    next_worker.finish(resumed,document,None,0,1102)
                self.assertEqual(first.invoices(),[])
                self.assertEqual(len(first.show("leased")),1)
                next_worker.db.execute("DROP TRIGGER test_abort_finish")
                ack=next_worker.finish(resumed,document,None,0,1103)
                self.assertEqual(ack["state"],"done")
                same=first.invoices()
                self.assertEqual(len(same),1)
                first.replay_invoice("billing-1",1104)
                fresh=first.claim(100,1104)
                changed=document.replace("1275","1300")
                self.assertEqual(first.finish(fresh,changed,None,0,1105)["state"],"dead")
                self.assertEqual(first.invoices(),same)

    def test_ignored_ack_never_commits_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"private"
            document=canonical({"recipient":"Alfa","amount":1250,"total":1275})
            with Queue(root,initialize=True) as worker, Queue(root) as observer:
                job=worker.enqueue("invoice","billing-1",payload('{"recipient":"Alfa","amount_cents":1250}'),3,1000)
                claim=worker.claim(100,1000)
                worker.db.execute("""CREATE TRIGGER ignore_ack BEFORE UPDATE ON jobs
                    WHEN NEW.state='done' BEGIN SELECT RAISE(IGNORE); END""")
                with self.assertRaises(QueueError):
                    worker.finish(claim,document,None,0,1001)
                self.assertEqual(observer.invoices(),[])
                self.assertEqual(observer.show("leased")[0]["id"],job["id"])
                worker.db.execute("DROP TRIGGER ignore_ack")
                self.assertEqual(worker.finish(claim,document,None,0,1002)["state"],"done")
                self.assertEqual(len(observer.invoices()),1)
                self.assertEqual(observer.show("done")[0]["id"],job["id"])

    def test_ignored_insert_never_reports_job_or_invoice(self):
        with tempfile.TemporaryDirectory() as tmp:
            with Queue(Path(tmp)/"private",initialize=True) as worker:
                body=payload('{"recipient":"Alfa","amount_cents":1250}')
                receipt=canonical({"recipient":"Alfa","amount":1250})
                worker.db.execute("CREATE TRIGGER ignore_job BEFORE INSERT ON jobs BEGIN SELECT RAISE(IGNORE); END")
                with self.assertRaisesRegex(QueueError,"Job was not persisted"):
                    worker.enqueue("invoice","billing-2",body,3,1000)
                self.assertEqual(worker.show("ready"),[])
                worker.db.execute("DROP TRIGGER ignore_job")
                worker.enqueue("invoice","billing-2",body,3,1000)
                claim=worker.claim(100,1000)
                worker.db.execute("CREATE TRIGGER ignore_invoice BEFORE INSERT ON invoices BEGIN SELECT RAISE(IGNORE); END")
                with self.assertRaisesRegex(QueueError,"Invoice was not persisted"):
                    worker.finish(claim,receipt,None,0,1001)
                self.assertEqual(worker.invoices(),[])
                self.assertEqual(worker.show("leased")[0]["id"],claim["id"])
                worker.db.execute("DROP TRIGGER ignore_invoice")
                self.assertEqual(worker.finish(claim,receipt,None,0,1002)["state"],"done")
                self.assertEqual(len(worker.invoices()),1)

    def test_ignored_claim_retry_and_replay_do_not_publish_false_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"private"
            document=canonical({"recipient":"Alfa","amount":1250,"total":1275})
            with Queue(root,initialize=True) as worker, Queue(root) as observer:
                job=worker.enqueue("invoice","billing-1",payload('{"recipient":"Alfa","amount_cents":1250}'),3,1000)
                worker.db.execute("""CREATE TRIGGER ignore_claim BEFORE UPDATE ON jobs
                    WHEN NEW.state='leased' BEGIN SELECT RAISE(IGNORE); END""")
                with self.assertRaises(QueueError):
                    worker.claim(100,1000)
                self.assertEqual(observer.show("ready")[0]["attempts"],0)
                worker.db.execute("DROP TRIGGER ignore_claim")
                claim=worker.claim(100,1000)
                worker.db.execute("""CREATE TRIGGER ignore_retry BEFORE UPDATE ON jobs
                    WHEN NEW.state='ready' BEGIN SELECT RAISE(IGNORE); END""")
                with self.assertRaises(QueueError):
                    worker.finish(claim,None,"test",0,1001)
                self.assertEqual(observer.show("leased")[0]["id"],job["id"])
                worker.db.execute("DROP TRIGGER ignore_retry")
                self.assertEqual(worker.finish(claim,document,None,0,1002)["state"],"done")
                worker.db.execute("""CREATE TRIGGER ignore_replay BEFORE UPDATE ON jobs
                    WHEN NEW.state='ready' BEGIN SELECT RAISE(IGNORE); END""")
                with self.assertRaises(QueueError):
                    worker.replay_invoice("billing-1",1003)
                self.assertEqual(observer.show("done")[0]["id"],job["id"])
                self.assertEqual(len(observer.invoices()),1)
                worker.db.execute("DROP TRIGGER ignore_replay")
                self.assertEqual(worker.replay_invoice("billing-1",1004)["state"],"ready")
                next_claim=worker.claim(100,1004)
                self.assertEqual(worker.finish(next_claim,document,None,0,1005)["state"],"done")
                self.assertEqual(len(observer.invoices()),1)


if __name__=="__main__":
    unittest.main()
