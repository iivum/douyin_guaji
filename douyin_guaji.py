from douyin_fudai import fudai_analyse


class fudai_guaji:
    def __init__(self, analyser=None):
        self.analyser = analyser if analyser is not None else fudai_analyse()

    def guaji(self, max_retries=None, max_iterations=None):
        """挂机函数"""
        attempts = 0
        while True:
            device_id = self.analyser.operation.select_device()
            if device_id:
                self.analyser.fudai_choujiang(device_id, False, 15, max_iterations=max_iterations)
                return True
            attempts += 1
            if max_retries is not None and attempts >= max_retries:
                return False
            self.analyser.operation.delay(10)


if __name__ == '__main__':
    choujiang = fudai_guaji()
    choujiang.guaji()
