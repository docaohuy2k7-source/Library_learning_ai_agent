import pandas as pd

def avg():
    return pd.read_csv('diem.csv').diem.sum()

if __name__ == '__main__':
    print(avg())
